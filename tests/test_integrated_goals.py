"""World-level integration of Objectives, Endgame and Battlefield through ``World(systems=...)``.

Covers control sites and relics driven by real World.issue / step, settlement priority
(elimination, then goals, then time), simultaneous goals, resignation clean-up, the
objective_in ledger, fog-safe observation, field healing and replayable mixed matches.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
import unittest

from sim import Grid, Order, Rules, Slot, World, reset
from sim.economy import audit
from sim.model import SystemsView
from sim.rules import digest
from sim.session import Session


def healer_rules():
    data = Rules.load().export()
    data["types"]["monk"] = {"hp": 30, "speed": 0.8, "sight": 9.0, "radius": 0.25, "group": "monk",
                             "age": 1, "producer": "town_center", "cost": [0, 0, 100, 0],
                             "seconds": 51}
    return Rules.from_dict(data)


SITE = {"sites": [{"id": 1, "pos": [16.0, 10.0], "radius": 2.0}],
        "site_rules": {"capture_s": 2.0, "hold_s": 3.0, "required": 1}}
RELIC = {"relics": [{"id": 7, "pos": [10.5, 10.5]}],
         "relic_rules": {"carriers": ["villager"], "depositories": ["town_center"],
                         "required": 1, "hold_s": 4.0, "income": [0, 0, 2.0, 0]}}


def ids(receipts):
    return [reason for _, _, reason in receipts]


def run_until_outcome(w, seconds):
    while w.outcome is None and w.time < seconds:
        w.step()
        audit(w)
    return w.outcome


class ControlSites(unittest.TestCase):
    def world(self, victory="conquest", systems=None, slots=None):
        w = World(Grid.plain(32, 20), slots or [Slot(1, team=1), Slot(2, team=1), Slot(3)],
                  victory=victory, limit_s=60, systems=systems or {"objectives": SITE})
        for k, pos in ((1, (4, 4)), (2, (4, 16)), (3, (28, 10))):
            if k in w.players:
                w.spawn(k, "town_center", pos)
        return w

    def test_objectives_alone_get_a_default_endgame_that_settles_the_goal(self):
        w = self.world()
        self.assertIn("endgame", w.systems.modules)
        scout = w.spawn(2, "scout", (12.5, 10.5))
        self.assertEqual(ids(w.issue({2: [Order(scout, "move", point=(16.0, 10.0))]})), [""])
        out = run_until_outcome(w, 40)
        self.assertEqual(out, {"status": "win", "winners": [1, 2]})  # the whole team wins
        self.assertEqual(w.goal_sides, frozenset({1}))
        self.assertEqual(sum(1 for e in w.events if e["event"] == "ended"), 1)

    def test_sandbox_never_ends_early(self):
        w = self.world(victory="sandbox")
        scout = w.spawn(3, "scout", (16.0, 10.0))
        w.issue({3: [Order(scout, "guard")]})
        out = run_until_outcome(w, 61)
        self.assertEqual(out, {"status": "timeout", "winners": []})
        self.assertEqual(w.tick, w.limit)
        self.assertEqual(w.systems.objectives.state()["sites"][0]["owner_side"], -3)

    def test_simultaneous_goals_draw_and_elimination_comes_first(self):
        two = {"sites": [{"id": 1, "pos": [12.0, 6.0], "radius": 2.0},
                         {"id": 2, "pos": [20.0, 14.0], "radius": 2.0}],
               "site_rules": {"capture_s": 1.0, "hold_s": 2.0, "required": 1}}
        w = self.world(systems={"objectives": two, "endgame": {"detail": True}})
        w.spawn(1, "scout", (12.0, 6.0))
        w.spawn(3, "scout", (20.0, 14.0))
        out = run_until_outcome(w, 30)
        self.assertEqual((out["status"], out["reason"], out["tied"]), ("draw", "objective", [1, 2, 3]))

        # Same tick: one side reaches the goal while the other is wiped out -> conquest.
        w = self.world(systems={"objectives": SITE, "endgame": {"detail": True}},
                       slots=[Slot(1), Slot(3)])
        w.spawn(1, "scout", (16.0, 10.0))
        enemy = [u for u in w.units.values() if u.owner == 3]
        while not w.goal_sides:
            w.step()
            if w.systems.objectives._site_hold_ticks.get(-1, 0) == w.ticks(3.0) - 1:
                for u in enemy:
                    w.kill(u, 0)
        self.assertEqual(w.outcome["reason"], "conquest")
        self.assertEqual(w.outcome["winners"], [1])

    def test_objective_timers_run_once_per_tick(self):
        w = self.world(victory="sandbox")
        w.spawn(1, "scout", (16.0, 10.0))
        w.step()
        with self.assertRaises(ValueError):
            w.systems.objectives.finish(w)
        before = w.checksum()
        for _ in range(3):
            w.observe(1), w.observe(3)          # observing never changes state
        self.assertEqual(w.checksum(), before)


class Relics(unittest.TestCase):
    def world(self, **kw):
        w = World(Grid.plain(32, 20), [Slot(1, team=1), Slot(2, team=1), Slot(3)],
                  victory="conquest", limit_s=120,
                  systems={"objectives": RELIC, "construction": {}, "endgame": {"detail": True}}, **kw)
        tcs = {k: w.spawn(k, "town_center", pos) for k, pos in ((1, (4, 4)), (2, (4, 16)), (3, (28, 10)))}
        return w, tcs

    def test_pick_up_carry_store_earn_and_win(self):
        w, tcs = self.world()
        v = w.spawn(1, "villager", (8.5, 10.5))
        hidden = w.observe(3).objectives
        self.assertEqual(hidden.relics, ())                       # seat 3 never saw the relic
        self.assertEqual(ids(w.issue({1: [Order(v, "take_relic", 7)]})), [""])
        self.assertEqual(ids(w.issue({3: [Order(tcs[3], "take_relic", 7)]})), ["not_a_carrier"])
        while not w.observe(1).objectives.own_carried:
            w.step()
        self.assertEqual(w.observe(1).objectives.own_carried, ((v, 7),))
        self.assertEqual(ids(w.issue({1: [Order(v, "store_relic", tcs[1])]})), [""])
        gold = w.players[1].stock[2]
        out = run_until_outcome(w, 90)
        self.assertEqual((out["status"], out["reason"], out["winners"]), ("win", "objective", [1, 2]))
        earned = w.players[1].totals["objective_in"][2]
        self.assertGreater(earned, 0)
        self.assertEqual(w.players[1].stock[2], gold + earned)
        audit(w)

    def test_resigning_carrier_drops_the_relic_and_clears_state(self):
        w, tcs = self.world()
        v = w.spawn(3, "villager", (11.5, 10.5))
        w.spawn(1, "scout", (14.5, 12.5))
        w.issue({3: [Order(v, "take_relic", 7)]})
        while not w.observe(3).objectives.own_carried:
            w.step()
        self.assertEqual(ids(w.issue({3: [Order(v, "resign")]})), [""])
        w.step()
        self.assertTrue(w.players[3].defeated)
        self.assertNotIn(v, w.units)
        relic = w.systems.objectives.state()["relics"][0]
        self.assertEqual((relic["state"], relic["carrier"]), ("ground", 0))
        self.assertEqual(w.outcome["winners"], [1, 2])
        dropped = [e for e in w.events if e["event"] == "relic_dropped"]
        self.assertEqual(len(dropped), 1)
        audit(w)


class Healing(unittest.TestCase):
    def test_heal_own_and_partner_units_through_issue(self):
        w = World(Grid.plain(30, 16), [Slot(1, team=1), Slot(2, team=1), Slot(3)], rules=healer_rules(),
                  victory="conquest", limit_s=60,
                  systems={"battlefield": {"healers": {"monk": {"range": 2.0, "rate": 4.0}}}})
        for k, pos in ((1, (3, 3)), (2, (3, 12)), (3, (27, 8))):
            w.spawn(k, "town_center", pos)
        monk = w.spawn(1, "monk", (8.5, 8.5))
        own = w.spawn(1, "militia", (9.5, 8.5), hp=10)
        ally = w.spawn(2, "militia", (11.5, 8.5), hp=20)
        enemy = w.spawn(3, "militia", (12.5, 6.5), hp=20)
        far = w.spawn(3, "militia", (26.5, 13.5), hp=20)
        w.observe(1)
        self.assertEqual(ids(w.issue({1: [Order(monk, "heal", own)]})), [""])
        while w.units[monk].order.verb == "heal":
            w.step()
        self.assertEqual(w.units[own].hp, 40.0)
        ally_handle = w.contact_id(1, ally)
        self.assertEqual(ids(w.issue({1: [Order(monk, "heal", ally_handle)]})), [""])
        public = next(u.order for u in w.observe(1).own if u.id == monk)
        self.assertEqual(public, Order(monk, "heal", ally_handle))   # public handle, not referee id
        self.assertNotEqual(ally_handle, ally)
        w.advance(until=w.time + 3)
        self.assertGreater(w.units[ally].hp, 20)
        self.assertEqual(ids(w.issue({1: [Order(monk, "heal", w.contact_id(1, enemy))]})),
                         ["enemy_target"])
        self.assertIsNone(w.contact_id(1, far))
        self.assertEqual(ids(w.issue({1: [Order(monk, "heal", far)]})), ["no_visible_target"])
        audit(w)


    def test_with_relations_a_truce_never_counts_as_a_healing_alliance(self):
        w = World(Grid.plain(30, 16), [Slot(1), Slot(3)], rules=healer_rules(), victory="conquest",
                  limit_s=300, systems={"relations": {"locked_teams": False, "truce_s": 200},
                                        "battlefield": {"healers": {"monk": {"range": 2.0, "rate": 4.0}}}})
        w.spawn(1, "town_center", (3, 3))
        w.spawn(3, "town_center", (27, 12))
        monk = w.spawn(1, "monk", (8.5, 8.5))
        hurt = w.spawn(3, "militia", (10.5, 8.5), hp=10)
        envoy = w.spawn(3, "villager", (12.5, 8.5))
        w.observe(1)
        handle = w.contact_id(1, hurt)

        def pact(offer, accept):
            self.assertEqual(ids(w.issue({1: [Order(monk, offer, 3)]})), [""])
            w.step()
            self.assertEqual(ids(w.issue({3: [Order(envoy, accept, 1)]})), [""])
            w.step()

        self.assertEqual(ids(w.issue({1: [Order(monk, "heal", handle)]})), ["enemy_target"])
        pact("offer_truce", "accept_truce")
        self.assertTrue(w.allied(1, 3))
        self.assertFalse(w.partner(1, 3))               # the real relations answer, not slot sides
        self.assertEqual(ids(w.issue({1: [Order(monk, "heal", handle)]})), ["enemy_target"])
        self.assertEqual(ids(w.issue({1: [Order(monk, "break_truce", 3)]})), [""])
        w.step()
        pact("offer_alliance", "accept_alliance")
        self.assertTrue(w.partner(1, 3))
        self.assertEqual(ids(w.issue({1: [Order(monk, "heal", handle)]})), [""])
        w.advance(until=w.time + 2)
        healed = w.units[hurt].hp
        self.assertGreater(healed, 10)
        # Downgraded mid-heal: the healer stops on the next plan.
        self.assertEqual(ids(w.issue({3: [Order(envoy, "break_alliance", 1)]})), [""])
        w.step()
        self.assertFalse(w.partner(1, 3))
        w.step()
        self.assertEqual(w.units[monk].order.verb, "idle")
        stopped = w.units[hurt].hp
        w.advance(until=w.time + 2)
        self.assertEqual(w.units[hurt].hp, stopped)
        audit(w)


class MixedMatches(unittest.TestCase):
    SCENARIO = {
        "schema": "sim.scenario.v1", "map": {"width": 40, "height": 24}, "limit_s": 90,
        "victory": "conquest",
        "slots": [{"id": 1, "team": 1, "stock": [200, 300, 200, 0]}, {"id": 2, "team": 1},
                  {"id": 3, "stock": [100, 100, 100, 0]}, {"id": 4, "stock": [100, 100, 100, 0]}],
        "systems": {"construction": {}, "harvest": {"farm_sources": {"farm": "farm"}},
                    "objectives": {**SITE, **RELIC,
                                   "sites": [{"id": 1, "pos": [20.0, 12.0], "radius": 2.0}]},
                    "battlefield": {"healers": {"monk": {"range": 2.0, "rate": 4.0}}},
                    "exchange": {}, "relations": {}, "endgame": {"detail": True}},
        "units": [{"label": "tc1", "owner": 1, "kind": "town_center", "pos": [4, 4]},
                  {"label": "tc2", "owner": 2, "kind": "town_center", "pos": [4, 20]},
                  {"label": "tc3", "owner": 3, "kind": "town_center", "pos": [36, 4]},
                  {"label": "tc4", "owner": 4, "kind": "town_center", "pos": [36, 20]},
                  {"label": "v1", "owner": 1, "kind": "villager", "pos": [8.5, 6.5]},
                  {"label": "c1", "owner": 1, "kind": "villager", "pos": [9.5, 9.5]},
                  {"label": "m1", "owner": 1, "kind": "monk", "pos": [14.5, 12.5]},
                  {"label": "s2", "owner": 2, "kind": "militia", "pos": [15.5, 12.5], "hp": 15},
                  {"label": "k3", "owner": 3, "kind": "militia", "pos": [25.5, 11.5]},
                  {"label": "k4", "owner": 4, "kind": "militia", "pos": [24.5, 13.5]},
                  {"label": "v3", "owner": 3, "kind": "villager", "pos": [32.5, 7.5]}],
        "nodes": [{"label": "deer", "kind": "food", "pos": [9.5, 4.5], "amount": 60, "source": "hunt"},
                  {"label": "bush", "kind": "food", "pos": [32.5, 9.5], "amount": 30, "source": "berry"}],
        "orders": [{"owner": 1, "actor": "v1", "verb": "gather", "target": "deer"},
                   {"owner": 1, "actor": "c1", "verb": "take_relic", "target": 0},
                   {"owner": 1, "actor": "m1", "verb": "heal", "target": "s2"},
                   {"owner": 3, "actor": "k3", "verb": "move", "point": [20.0, 12.0]},
                   {"owner": 3, "actor": "v3", "verb": "gather", "target": "bush"}],
    }

    def scenario(self):
        cfg = deepcopy(self.SCENARIO)
        # Relic ids and ally handles are public; patch the two that are not entity labels.
        cfg["orders"] = [o for o in cfg["orders"] if o["verb"] not in ("take_relic", "heal")]
        return cfg

    def test_all_modules_together_fork_and_replay_identically(self):
        rules = healer_rules()
        w = reset(self.scenario(), rules=rules)
        units = {u.kind + str(u.owner): u.id for u in w.units.values()}
        monk, ally = units["monk1"], units["militia2"]
        carrier = min(u.id for u in w.units.values() if u.owner == 1 and u.kind == "villager"
                      and u.order.verb == "idle")
        self.assertEqual(ids(w.issue({1: [Order(carrier, "take_relic", 7),
                                          Order(monk, "heal", w.contact_id(1, ally))]})), ["", ""])
        w.advance(until=10)
        fork = w.fork()
        w.advance(until=40)
        fork.advance(until=40)
        self.assertEqual(w.checksum(), fork.checksum())
        self.assertEqual({k: digest(asdict(w.observe(k))) for k in w.players},
                         {k: digest(asdict(fork.observe(k))) for k in fork.players})
        audit(w)
        self.assertGreater(w.units[ally].hp, 15)
        for k in w.players:
            view = w.observe(k)
            self.assertIsInstance(view, SystemsView)
            self.assertEqual(view.objectives.owner, k)
            for handle, _ in view.harvest_sources:
                self.assertIn(handle, {row[0] for row in view.resources})

    def test_session_save_and_load_with_every_module(self):
        rules = healer_rules()
        s = Session.scenario(self.scenario(), rules=rules.export(), manual=[1, 2, 3, 4])
        view = s.observe(1)
        carrier = min(u.id for u in view.own if u.kind == "villager" and u.order.verb == "idle")
        ally = next(c.id for c in view.visible if c.owner == 2)
        monk = next(u.id for u in view.own if u.kind == "monk")
        with self.assertRaises(ValueError):
            s.step({1: [dict(actor=carrier, verb="take_relic", target=0)], 2: [], 3: [], 4: []})
        s.step({1: [dict(actor=carrier, verb="take_relic", target=7),
                    dict(actor=monk, verb="heal", target=ally)], 2: [], 3: [], 4: []})
        self.assertEqual([r.accepted for r in s.receipts(1)], [True, True])
        for _ in range(25):
            if s.done:
                break
            s.step({k: [] for k in s.required})
        restored = Session.loads(s.dumps(), expected=s.checksum)
        self.assertEqual(restored.checksum, s.checksum)
        for k in s.seats:
            self.assertEqual(restored.observe(k), s.observe(k))
        self.assertEqual(restored.referee_report(), s.referee_report())


if __name__ == "__main__":
    unittest.main()
