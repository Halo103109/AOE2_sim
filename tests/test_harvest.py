"""Tests for independent harvest sources, preparation work, decay and conservation."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import fields
import json
from math import hypot, inf, nan
from pathlib import Path
import tempfile
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim import combat, economy
from sim.economy import audit as audit_economy
from sim.harvest import Harvest, MICRO, default_config
from sim.model import Node


def _bundle(resource: str, amount: int) -> tuple[int, int, int, int]:
    return (
        amount if resource == "food" else 0,
        amount if resource == "wood" else 0,
        amount if resource == "gold" else 0,
        amount if resource == "stone" else 0,
    )


def _issue_with_harvest(w: World, harvest: Harvest, intents: dict) -> tuple:
    """Host-side order installation hooking harvest.allowed into gather commands."""
    if w.outcome is not None:
        raise ValueError("closed world")
    w._refresh()
    pending = []
    for owner, orders in intents.items():
        if owner not in w.players:
            raise ValueError(f"unknown player {owner}")
        sites = None
        for o in orders:
            if not isinstance(o, Order):
                raise TypeError("expected Order")
            if o.point is not None:
                o = Order(o.actor, o.verb, o.target, tuple(o.point), o.item)
            if o.verb == "attack" and o.target in w.players[owner].identities:
                o = Order(o.actor, o.verb, w.players[owner].identities[o.target], o.point, o.item)
            if o.verb == "gather":
                if sites is None:
                    sites = tuple(w.players[owner].resources)
                target = (
                    sites[-o.target - 1]
                    if type(o.target) is int and -len(sites) <= o.target < 0
                    else 0
                )
                o = Order(o.actor, o.verb, target, o.point, o.item)
            pending.append((owner, o))

    counts = Counter((owner, o.actor) for owner, o in pending)
    result = []
    for owner, o in sorted(pending, key=lambda pair: pair[0]):
        if counts[owner, o.actor] > 1:
            reason = "conflict"
        elif o.verb == "gather":
            p = w.players[owner]
            u = w.units.get(o.actor)
            if not u or u.owner != owner or u.inside or p.defeated:
                reason = "unavailable"
            else:
                known = p.resources.get(o.target)
                node = w.nodes.get(o.target) if known else None
                if not known or node is None or not harvest.allowed(w, u, node):
                    reason = "unknown_resource"
                elif node.farm:
                    if not known[3]:
                        reason = "spent_site"
                    elif any(
                        v.owner == u.owner
                        and v.id != u.id
                        and v.order.verb == "gather"
                        and v.order.target == o.target
                        for v in w.units.values()
                    ):
                        reason = "field_busy"
                    else:
                        reason = ""
                else:
                    reason = ""
                if not reason and u.order != o:
                    u.assign(o)
                    if u.mine != o.target:
                        u.work = 0
                        u.mine = o.target
        else:
            reason = w._install(owner, o)
        result.append((owner, o.actor, reason))
        w.event(
            "rejected" if reason else "accepted",
            o.actor,
            owner=owner,
            verb=o.verb,
            target=o.target,
            point=o.point,
            item=o.item,
            reason=reason,
        )
    return tuple(result)


def _collect_with_harvest(w: World, harvest: Harvest, u, moves: dict) -> None:
    """Mirror sim.economy._collect while delegating work and accounting to Harvest."""
    n = w.nodes[u.order.target]
    s = w.spec(u)
    exhausted = not w.players[u.owner].resources[n.id][3]
    if exhausted and not u.cargo:
        u.assign(Order(u.id, "idle"))
        w.event("depleted", u.id, target=n.id)
        return
    if u.cargo and (u.returning or u.cargo >= s.capacity or n.kind != u.cargo_kind or exhausted):
        u.returning = True
        drops = [
            v
            for v in w.units.values()
            if v.owner == u.owner
            and not v.builders_needed
            and w.spec(v).medium == s.medium
            and u.cargo_kind in w.spec(v).accepts
        ]
        if not drops:
            return
        depot = min(drops, key=lambda v: combat.separation(u, v, s, w.spec(v)))
        building = w.spec(depot)
        if combat.separation(u, depot, s, building) > 0.85:
            combat.travel(w, u, depot.pos, 0.8 + s.radius + building.footprint / 2, moves)
            return
        economy._credit(w.players[u.owner], _bundle(u.cargo_kind, u.cargo), "delivered")
        w.event("delivery", u.id, target=depot.id, resource=u.cargo_kind, amount=u.cargo)
        u.cargo, u.cargo_kind, u.returning = 0, "", False
        if exhausted:
            u.assign(Order(u.id, "idle"))
            w.event("depleted", u.id, target=n.id)
        u.path.clear()
        return

    radius = 1 + (w.spec(w.units[n.farm]).footprint / 2 if n.farm in w.units else 0)
    if hypot(u.x - n.pos[0], u.y - n.pos[1]) > radius + 1e-8:
        combat.travel(w, u, n.pos, radius, moves)
        return
    if not n.amount:
        if u.cargo:
            u.returning = True
            return
        u.assign(Order(u.id, "idle"))
        w.event("depleted", u.id, target=n.id)
        return

    base = round(w.players[u.owner].rates[n.kind] * MICRO)
    u.work += harvest.work(w, u, n, base)
    units = min(n.amount, s.capacity - u.cargo, u.work // (w.hz * MICRO))
    if units:
        u.work -= units * w.hz * MICRO
        u.cargo_kind = n.kind
        u.cargo += units
        n.amount -= units
        w.players[u.owner].log_cost("collected", _bundle(n.kind, units))
        harvest.on_collect(w, u, n, units)


def step_with_harvest(w: World, harvest: Harvest, intents=None) -> tuple[dict, ...]:
    """Advance a real World by one tick with Harvest plugged into gather + finish."""
    if w.outcome is not None:
        raise ValueError("cannot step a finished match")
    w._refresh()
    if intents:
        _issue_with_harvest(w, harvest, intents)
    w.tick += 1
    for p in w.players.values():
        p.work_seen.clear()
    moves = {}
    committed = []
    for u in list(w.units.values()):
        if u.inside or u.builders_needed or w.players[u.owner].defeated:
            continue
        if u.order.verb == "gather":
            _collect_with_harvest(w, harvest, u, moves)
        elif u.order.verb in ("finish", "board"):
            before_renewing = None
            host = w.units.get(u.order.target)
            if u.order.verb == "finish" and host is not None and host.renewing:
                before_renewing = host
            economy.plan(w, u, moves)
            if before_renewing is not None and not before_renewing.renewing and before_renewing.resource_id:
                rnode = w.nodes[before_renewing.resource_id]
                harvest.on_renew(w, rnode, rnode.amount)
        elif u.order.verb != "idle":
            combat.plan(w, u, moves, committed)
    combat.move(w, moves)
    combat.release(w, committed)
    combat.resolve(w)
    economy.produce(w)
    w._dirty = True
    events = harvest.finish(w)
    w._finish()
    return events


def advance_with_harvest(w: World, harvest: Harvest, intents=None, *, until: float):
    tick = w.ticks(until)
    if tick < w.tick or abs(tick / w.hz - until) > 1e-8:
        raise ValueError("until must be a future tick boundary")
    receipts = _issue_with_harvest(w, harvest, intents) if intents else ()
    while w.tick < tick and w.outcome is None:
        step_with_harvest(w, harvest)
    return receipts


class HarvestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()
        cls.cfg = default_config()

    def test_unregistered_nodes_preserve_default_behavior(self):
        def make_world():
            w = World(Grid.plain(32, 24, water_y=16), [Slot(1)], rules=self.rules, hz=4, limit_s=200)
            w.spawn(1, "town_center", (6, 8))
            w.spawn(1, "dock", (10.5, 17.5))
            v = w.spawn(1, "villager", (11.5, 8.5))
            ship = w.spawn(1, "fishing_ship", (14, 19))
            berry_plain = w.resource("food", (12.5, 8.5), 35)
            fish_plain = w.resource("food", (16, 19), 24, medium="water")
            return w, v, ship, berry_plain, fish_plain

        w_base, v1, s1, n1, f1 = make_world()
        w_harv, v2, s2, n2, f2 = make_world()
        h = Harvest(self.cfg)
        self.assertIsNone(h.source(n2))
        self.assertIsNone(h.source(f2))
        self.assertTrue(h.allowed(w_harv, w_harv.units[v2], w_harv.nodes[n2]))
        self.assertFalse(h.allowed(w_harv, w_harv.units[v2], w_harv.nodes[f2]))
        self.assertTrue(h.allowed(w_harv, w_harv.units[s2], w_harv.nodes[f2]))
        self.assertFalse(h.allowed(w_harv, w_harv.units[s2], w_harv.nodes[n2]))

        base_food = round(self.rules.rates["food"] * MICRO)
        self.assertEqual(h.work(w_harv, w_harv.units[v2], w_harv.nodes[n2], base_food), base_food)

        w_base.advance(
            {1: [Order(v1, "gather", w_base.resource_handle(1, n1)),
                 Order(s1, "gather", w_base.resource_handle(1, f1))]},
            until=120,
        )
        advance_with_harvest(
            w_harv,
            h,
            {1: [Order(v2, "gather", w_harv.resource_handle(1, n2)),
                 Order(s2, "gather", w_harv.resource_handle(1, f2))]},
            until=120,
        )
        self.assertEqual(w_harv.players[1].stock, w_base.players[1].stock)
        self.assertEqual(w_harv.nodes[n2].amount, w_base.nodes[n1].amount)
        self.assertEqual(w_harv.nodes[f2].amount, w_base.nodes[f1].amount)
        self.assertEqual(w_harv.checksum(), w_base.checksum())
        audit_economy(w_harv)
        h.audit(w_harv)

    def test_multiple_food_sources_different_units_rates_and_decay(self):
        w = World(Grid.plain(40, 26, water_y=16), [Slot(1, stock=(0, 200, 0, 0))], rules=self.rules, hz=4, limit_s=200)
        w.spawn(1, "town_center", (6, 8))
        w.spawn(1, "mill", (11, 8))
        w.spawn(1, "dock", (10.5, 17.5))

        n_berry = w.resource("food", (16.0, 6.5), 100)
        farm_unit = w.spawn(1, "farm", (16, 10))
        n_farm = w.units[farm_unit].resource_id
        n_hunt = w.resource("food", (22.0, 6.5), 140)
        n_shore = w.resource("food", (14.5, 16.3), 120, medium="water")
        n_deep = w.resource("food", (21.0, 18.5), 150, medium="water")

        v_berry = w.spawn(1, "villager", (15.5, 6.5))
        v_farm = w.spawn(1, "villager", (15.5, 10.0))
        v_hunt = w.spawn(1, "villager", (21.5, 6.5))
        v_shore = w.spawn(1, "villager", (14.5, 15.5))
        ship_deep = w.spawn(1, "fishing_ship", (20.5, 18.5))
        ship_shore = w.spawn(1, "fishing_ship", (14.5, 17.0))
        soldier = w.spawn(1, "militia", (15.0, 6.5))

        h = Harvest(self.cfg)
        h.register(w, w.nodes[n_berry], "berry")
        h.register(w, w.nodes[n_farm], "farm")
        h.register(w, w.nodes[n_hunt], "hunt")
        h.register(w, w.nodes[n_shore], "shore_fish")
        h.register(w, w.nodes[n_deep], "deep_fish")

        self.assertEqual(h.source(n_berry), "berry")
        self.assertEqual(h.source(n_farm), "farm")
        self.assertEqual(h.source(n_hunt), "hunt")
        self.assertEqual(h.source(n_shore), "shore_fish")
        self.assertEqual(h.source(n_deep), "deep_fish")

        # Unit restrictions on the same resource kind ("food").
        self.assertTrue(h.allowed(w, w.units[v_berry], w.nodes[n_berry]))
        self.assertFalse(h.allowed(w, w.units[ship_deep], w.nodes[n_berry]))
        self.assertFalse(h.allowed(w, w.units[soldier], w.nodes[n_berry]))
        self.assertTrue(h.allowed(w, w.units[v_shore], w.nodes[n_shore]))
        self.assertTrue(h.allowed(w, w.units[ship_shore], w.nodes[n_shore]))
        self.assertFalse(h.allowed(w, w.units[v_shore], w.nodes[n_deep]))
        self.assertTrue(h.allowed(w, w.units[ship_deep], w.nodes[n_deep]))

        # Host order rejection for disallowed gatherer on deep_fish.
        bad = _issue_with_harvest(w, h, {1: [Order(v_shore, "gather", w.resource_handle(1, n_deep))]})
        self.assertEqual(bad[0][2], "unknown_resource")

        # Harvest for 20 seconds (staying below capacity for villagers or tracking total collected).
        orders = [
            Order(v_berry, "gather", w.resource_handle(1, n_berry)),
            Order(v_farm, "gather", w.resource_handle(1, n_farm)),
            Order(v_hunt, "gather", w.resource_handle(1, n_hunt)),
            Order(v_shore, "gather", w.resource_handle(1, n_shore)),
            Order(ship_deep, "gather", w.resource_handle(1, n_deep)),
        ]
        receipts = _issue_with_harvest(w, h, {1: orders})
        self.assertFalse(any(r[2] for r in receipts), receipts)

        # Advance 20s: villagers won't exceed capacity 10 on berry/farm/hunt/shore; check collected rates & decay!
        advance_with_harvest(w, h, until=20.0)
        st = h.state()["nodes"]
        c_berry = st[str(n_berry)]["collected"]
        c_farm = st[str(n_farm)]["collected"]
        c_hunt = st[str(n_hunt)]["collected"]
        c_shore = st[str(n_shore)]["collected"]
        c_deep = st[str(n_deep)]["collected"]

        # Berry (0.9x) < Farm (1.0x) < Shore fish (1.15x for villager) < Deep fish (1.5x for ship)
        self.assertLess(c_berry, c_farm)
        self.assertLess(c_farm, c_shore)
        self.assertLess(c_shore, c_deep)
        # Hunt (2.5s prep, then 1.28x): in 17.5s collects floor(17.5 * 0.32 * 1.28) = 7, more than farm (6)
        self.assertEqual(c_farm, 6)
        self.assertEqual(c_hunt, 7)
        self.assertEqual(st[str(n_berry)]["decayed"], 0)
        self.assertEqual(st[str(n_farm)]["decayed"], 0)
        self.assertEqual(st[str(n_shore)]["decayed"], 0)
        self.assertEqual(st[str(n_deep)]["decayed"], 0)
        # Hunt decayed for 17.5s at 0.4/s -> 7 units lost to decay!
        self.assertEqual(st[str(n_hunt)]["decayed"], 7)

        audit_economy(w)
        h.audit(w)

    def test_same_medium_same_kind_unit_restrictions_with_custom_rules(self):
        rules_data = self.rules.export()
        rules_data["types"]["forager"] = dict(rules_data["types"]["villager"], gathers=["food"])
        rules_data["types"]["hunter"] = dict(rules_data["types"]["villager"], gathers=["food"])
        custom_rules = Rules.from_dict(rules_data)
        custom_harvest_cfg = {
            "schema": "sim.harvest.v1",
            "label": "specialist-food",
            "sources": {
                "berry": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["forager"],
                    "rate_multiplier": 0.9,
                },
                "hunt": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["hunter"],
                    "prep_seconds": 1.0,
                    "rate_multiplier": 1.3,
                    "decay_start": "after_prep",
                    "decay_rate": 0.5,
                },
            },
        }
        w = World(Grid.plain(24, 16), [Slot(1)], rules=custom_rules, hz=4)
        forager = w.spawn(1, "forager", (6, 8))
        hunter = w.spawn(1, "hunter", (10, 8))
        n_berry = w.resource("food", (6.5, 8), 50)
        n_hunt = w.resource("food", (10.5, 8), 50)
        h = Harvest(custom_harvest_cfg)
        h.register(w, w.nodes[n_berry], "berry")
        h.register(w, w.nodes[n_hunt], "hunt")

        self.assertTrue(h.allowed(w, w.units[forager], w.nodes[n_berry]))
        self.assertFalse(h.allowed(w, w.units[forager], w.nodes[n_hunt]))
        self.assertTrue(h.allowed(w, w.units[hunter], w.nodes[n_hunt]))
        self.assertFalse(h.allowed(w, w.units[hunter], w.nodes[n_berry]))
        # Safety check: work() returns 0 for disallowed unit even if called directly.
        base = round(custom_rules.rates["food"] * MICRO)
        self.assertEqual(h.work(w, w.units[forager], w.nodes[n_hunt], base), 0)
        self.assertEqual(h.work(w, w.units[hunter], w.nodes[n_berry], base), 0)

    def test_decay_starts_only_when_harvest_begins(self):
        cfg = {
            "schema": "sim.harvest.v1",
            "sources": {
                "carcass_on_harvest": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager"],
                    "prep_seconds": 0,
                    "rate_multiplier": 1.0,
                    "decay_start": "on_harvest",
                    "decay_rate": 0.5,
                },
                "game_after_prep": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager"],
                    "prep_seconds": 2.0,
                    "rate_multiplier": 1.25,
                    "decay_start": "after_prep",
                    "decay_rate": 0.5,
                },
                "immediate_rot": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager"],
                    "prep_seconds": 0,
                    "rate_multiplier": 1.0,
                    "decay_start": "on_register",
                    "decay_rate": 0.5,
                },
            },
        }
        w = World(Grid.plain(32, 20), [Slot(1)], rules=self.rules, hz=4, limit_s=200)
        v1 = w.spawn(1, "villager", (5, 5))
        v2 = w.spawn(1, "villager", (10, 5))
        n_harv = w.resource("food", (5.5, 5), 20)
        n_prep = w.resource("food", (10.5, 5), 20)
        n_reg = w.resource("food", (20.5, 5), 10)

        h = Harvest(cfg)
        h.register(w, w.nodes[n_harv], "carcass_on_harvest")
        h.register(w, w.nodes[n_prep], "game_after_prep")
        h.register(w, w.nodes[n_reg], "immediate_rot")

        # 10 seconds with NO workers harvesting: only on_register decays (5 units).
        advance_with_harvest(w, h, until=10.0)
        self.assertEqual(w.nodes[n_harv].amount, 20)
        self.assertEqual(w.nodes[n_prep].amount, 20)
        self.assertEqual(w.nodes[n_reg].amount, 5)

        # Start harvesting both at t=10.0s, run for 2.0s (to t=12.0s).
        advance_with_harvest(
            w,
            h,
            {
                1: [
                    Order(v1, "gather", w.resource_handle(1, n_harv)),
                    Order(v2, "gather", w.resource_handle(1, n_prep)),
                ]
            },
            until=12.0,
        )
        st = h.state()["nodes"]
        # n_harv decayed 1 unit (2s * 0.5/s), collected 0 (2s * 0.32 < 1).
        self.assertEqual(st[str(n_harv)]["decayed"], 1)
        self.assertEqual(w.nodes[n_harv].amount, 19)
        # n_prep just finished 2.0s prep: 0 collected, 0 decayed yet, decay now active!
        self.assertEqual(st[str(n_prep)]["collected"], 0)
        self.assertEqual(st[str(n_prep)]["decayed"], 0)
        self.assertTrue(st[str(n_prep)]["decay_active"])

        # Interrupt v1 & v2 (go idle); decay MUST continue on both n_harv and n_prep!
        advance_with_harvest(
            w,
            h,
            {1: [Order(v1, "idle"), Order(v2, "idle")]},
            until=16.0,
        )
        st = h.state()["nodes"]
        self.assertEqual(st[str(n_harv)]["decayed"], 3)  # 6s * 0.5
        self.assertEqual(st[str(n_prep)]["decayed"], 2)  # 4s * 0.5 after prep

        # Let n_reg finish decaying to 0 -> depleted event fired once with cause="decay".
        advance_with_harvest(w, h, until=65.0)
        self.assertEqual(w.nodes[n_reg].amount, 0)
        self.assertEqual(w.nodes[n_harv].amount, 0)
        self.assertEqual(w.nodes[n_prep].amount, 0)
        depleted_events = [e for e in w.events if e["event"] == "harvest_depleted"]
        self.assertEqual(len(depleted_events), 3)
        self.assertTrue(all(e["cause"] == "decay" for e in depleted_events))
        audit_economy(w)
        h.audit(w)

    def test_interruption_and_repeated_orders(self):
        # 1) Prep interruption & handoff to another worker on forest (prep_seconds=2.0).
        w = World(Grid.plain(24, 16), [Slot(1)], rules=self.rules, hz=4, limit_s=100)
        w.spawn(1, "town_center", (4, 8))
        v1 = w.spawn(1, "villager", (9.5, 8))
        v2 = w.spawn(1, "villager", (10.5, 8))
        tree = w.resource("wood", (10.0, 8), 50)
        h = Harvest(self.cfg)
        h.register(w, w.nodes[tree], "forest")
        handle = w.resource_handle(1, tree)

        # v1 chops for 1.0s (half of 2.0s prep), then interrupted for 4.0s.
        advance_with_harvest(w, h, {1: [Order(v1, "gather", handle)]}, until=1.0)
        self.assertEqual(h.state()["nodes"][str(tree)]["prep_left"], [1, 1])
        advance_with_harvest(w, h, {1: [Order(v1, "idle")]}, until=5.0)
        self.assertEqual(h.state()["nodes"][str(tree)]["prep_left"], [1, 1])
        self.assertEqual(w.nodes[tree].amount, 50)

        # v2 resumes and finishes remaining 1.0s prep + harvests for 5.0s.
        advance_with_harvest(w, h, {1: [Order(v2, "gather", handle)]}, until=6.0)
        self.assertEqual(h.state()["nodes"][str(tree)]["prep_left"], [0, 1])
        self.assertEqual(w.nodes[tree].amount, 50)
        advance_with_harvest(w, h, until=11.0)
        # 5.0s * 0.36 = 1.8 -> 1 unit collected.
        self.assertEqual(w.units[v2].cargo, 1)
        self.assertEqual(w.nodes[tree].amount, 49)

        # 2) Repeated identical gather orders every tick match single initial order.
        def run_orders(repeat: bool):
            ww = World(Grid.plain(24, 16), [Slot(1)], rules=self.rules, hz=4, limit_s=100)
            ww.spawn(1, "town_center", (4, 8))
            vv = ww.spawn(1, "villager", (9.5, 8))
            nn = ww.resource("food", (10.0, 8), 60)
            hh = Harvest(self.cfg)
            hh.register(ww, ww.nodes[nn], "hunt")
            hd = ww.resource_handle(1, nn)
            if not repeat:
                advance_with_harvest(ww, hh, {1: [Order(vv, "gather", hd)]}, until=15.0)
            else:
                for _ in range(60):
                    step_with_harvest(ww, hh, {1: [Order(vv, "gather", hd)]})
            return ww, hh, nn

        w_once, h_once, n_once = run_orders(False)
        w_rep, h_rep, n_rep = run_orders(True)
        self.assertEqual(w_once.nodes[n_once].amount, w_rep.nodes[n_rep].amount)
        self.assertEqual(w_once.players[1].stock, w_rep.players[1].stock)
        self.assertEqual(h_once.state(), h_rep.state())
        audit_economy(w)
        h.audit(w)
        audit_economy(w_rep)
        h_rep.audit(w_rep)

    def test_multiple_workers_taking_last_unit_never_negative(self):
        w = World(Grid.plain(24, 16), [Slot(1)], rules=self.rules, hz=4, limit_s=200)
        w.spawn(1, "town_center", (5, 8))
        workers = [
            w.spawn(1, "villager", (9.5 + 0.1 * i, 8.0 + (0.1 if i % 2 else -0.1)))
            for i in range(6)
        ]
        n_hunt = w.resource("food", (9.8, 8.0), 7)
        n_tiny = w.resource("food", (9.8, 9.0), 1)
        h = Harvest(self.cfg)
        h.register(w, w.nodes[n_hunt], "hunt")
        h.register(w, w.nodes[n_tiny], "berry")

        # 6 workers race for the 1-unit berry first.
        hd_tiny = w.resource_handle(1, n_tiny)
        _issue_with_harvest(w, h, {1: [Order(u, "gather", hd_tiny) for u in workers]})
        for _ in range(120):
            step_with_harvest(w, h)
            self.assertGreaterEqual(w.nodes[n_tiny].amount, 0)
            self.assertGreaterEqual(w.nodes[n_hunt].amount, 0)
        self.assertEqual(w.nodes[n_tiny].amount, 0)
        self.assertEqual(w.players[1].stock[0], 1)
        self.assertTrue(all(w.units[u].cargo == 0 for u in workers))
        self.assertEqual(
            sum(1 for e in w.events if e["event"] == "harvest_depleted" and e["actor"] == n_tiny),
            1,
        )

        # Now all 6 workers race on the 7-unit decaying hunt carcass.
        hd_hunt = w.resource_handle(1, n_hunt)
        _issue_with_harvest(w, h, {1: [Order(u, "gather", hd_hunt) for u in workers]})
        for _ in range(200):
            step_with_harvest(w, h)
            self.assertGreaterEqual(w.nodes[n_hunt].amount, 0)
        self.assertEqual(w.nodes[n_hunt].amount, 0)
        self.assertTrue(all(w.units[u].cargo == 0 for u in workers))
        st_hunt = h.state()["nodes"][str(n_hunt)]
        self.assertEqual(st_hunt["collected"] + st_hunt["decayed"], 7)
        self.assertEqual(w.players[1].stock[0], 1 + st_hunt["collected"])
        self.assertEqual(
            sum(1 for e in w.events if e["event"] == "harvest_depleted" and e["actor"] == n_hunt),
            1,
        )
        audit_economy(w)
        h.audit(w)

    def test_equal_time_consistency_across_different_hz(self):
        cfg = {
            "schema": "sim.harvest.v1",
            "sources": {
                "berry": {"kind": "food", "medium": "land", "gatherers": ["villager"], "rate_multiplier": 0.9},
                "hunt": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager"],
                    "prep_seconds": 1.5,
                    "rate_multiplier": 1.25,
                    "decay_start": "after_prep",
                    "decay_rate": 0.4,
                },
                "frac_hunt": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager"],
                    "prep_seconds": 1.3,
                    "rate_multiplier": 1.0,
                    "decay_start": "after_prep",
                    "decay_rate": 0.5,
                },
                "herd": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager"],
                    "prep_seconds": 0,
                    "rate_multiplier": 1.0,
                    "decay_start": "on_harvest",
                    "decay_rate": 0.3,
                },
                "reg_rot": {
                    "kind": "food",
                    "medium": "land",
                    "gatherers": ["villager"],
                    "prep_seconds": 0,
                    "rate_multiplier": 1.0,
                    "decay_start": "on_register",
                    "decay_rate": 0.25,
                },
            },
        }
        # High capacity so no 1-tick deposit trip boundary differs across hz.
        rules_data = self.rules.export()
        rules_data["types"]["villager"]["capacity"] = 100
        rules_big = Rules.from_dict(rules_data)

        def simulate(hz: int):
            w = World(Grid.plain(36, 20), [Slot(1)], rules=rules_big, hz=hz, limit_s=100)
            v_berry = w.spawn(1, "villager", (4, 5))
            v_hunt1 = w.spawn(1, "villager", (9, 5))
            v_hunt2 = w.spawn(1, "villager", (9.2, 5.2))
            v_frac = w.spawn(1, "villager", (14, 5))
            v_herd = w.spawn(1, "villager", (19, 5))

            n_berry = w.resource("food", (4.5, 5), 100)
            n_hunt = w.resource("food", (9.5, 5), 100)
            n_frac = w.resource("food", (14.5, 5), 100)
            n_herd = w.resource("food", (19.5, 5), 100)

            h = Harvest(cfg)
            h.register(w, w.nodes[n_berry], "berry")
            h.register(w, w.nodes[n_hunt], "hunt")
            h.register(w, w.nodes[n_frac], "frac_hunt")
            h.register(w, w.nodes[n_herd], "herd")

            orders = [
                Order(v_berry, "gather", w.resource_handle(1, n_berry)),
                Order(v_hunt1, "gather", w.resource_handle(1, n_hunt)),
                Order(v_hunt2, "gather", w.resource_handle(1, n_hunt)),
                Order(v_frac, "gather", w.resource_handle(1, n_frac)),
                Order(v_herd, "gather", w.resource_handle(1, n_herd)),
            ]
            advance_with_harvest(w, h, {1: orders}, until=4.0)
            # Register a mid-game on_register decaying node at exact t=4.0s.
            n_reg = w.resource("food", (29.5, 5), 50)
            h.register(w, w.nodes[n_reg], "reg_rot")
            advance_with_harvest(w, h, until=12.0)

            audit_economy(w)
            h.audit(w)
            st = h.state()["nodes"]
            summary = {}
            for label, nid in (
                ("berry", n_berry),
                ("hunt", n_hunt),
                ("frac", n_frac),
                ("herd", n_herd),
                ("reg", n_reg),
            ):
                row = st[str(nid)]
                summary[label] = (
                    w.nodes[nid].amount,
                    row["collected"],
                    row["decayed"],
                    tuple(row["prep_left"]),
                    tuple(row["decay_acc"]),
                )
            return summary

        baseline = simulate(1)
        # Ensure non-trivial progress actually occurred on every source!
        self.assertGreater(baseline["berry"][1], 0)
        self.assertGreater(baseline["hunt"][1], 0)
        self.assertGreater(baseline["hunt"][2], 0)
        self.assertGreater(baseline["frac"][1], 0)
        self.assertGreater(baseline["frac"][2], 0)
        self.assertGreater(baseline["herd"][2], 0)
        self.assertEqual(baseline["reg"][2], 2)  # 8s * 0.25/s = 2

        for hz in (2, 4, 5, 8, 10):
            with self.subTest(hz=hz):
                self.assertEqual(simulate(hz), baseline)

    def test_snapshot_json_roundtrip_and_replay_isolation(self):
        w = World(Grid.plain(28, 18), [Slot(1)], rules=self.rules, hz=4, limit_s=150)
        w.spawn(1, "town_center", (5, 8))
        v1 = w.spawn(1, "villager", (10, 8))
        v2 = w.spawn(1, "villager", (10.2, 8.2))
        n_hunt = w.resource("food", (10.5, 8), 80)
        h = Harvest(self.cfg)
        h.register(w, w.nodes[n_hunt], "hunt")
        hd = w.resource_handle(1, n_hunt)

        # Advance partway through prep + harvest + decay.
        advance_with_harvest(w, h, {1: [Order(v1, "gather", hd), Order(v2, "gather", hd)]}, until=6.5)

        # JSON round-trip of state() + World.fork().
        state_before = h.state()
        raw_json = json.dumps(state_before, allow_nan=False, sort_keys=True)
        # Mutating returned dict must not affect h.
        state_before["nodes"][str(n_hunt)]["collected"] = 999
        self.assertNotEqual(h.state()["nodes"][str(n_hunt)]["collected"], 999)

        w_replay = w.fork()
        h_replay = Harvest.from_state(self.cfg, json.loads(raw_json))
        self.assertEqual(h_replay.checksum(), h.checksum())

        w_branch = w.fork()
        h_branch = h.fork()

        # Continue original and JSON-restored replay identically until full depletion.
        advance_with_harvest(w, h, until=110.0)
        advance_with_harvest(w_replay, h_replay, until=110.0)
        self.assertEqual(w.checksum(), w_replay.checksum())
        self.assertEqual(h.checksum(), h_replay.checksum())
        self.assertEqual(h.state(), h_replay.state())

        # Also verify standard deepcopy((w, h)) works cleanly for combined snapshots.
        w_pair, h_pair = deepcopy((w_branch, h_branch))
        self.assertEqual(h_pair.checksum(), h_branch.checksum())

        # Diverge forked branch by idling workers -> must not contaminate original!
        advance_with_harvest(w_branch, h_branch, {1: [Order(v1, "idle"), Order(v2, "idle")]}, until=110.0)
        self.assertLess(w_branch.players[1].stock[0], w.players[1].stock[0])
        self.assertLess(
            h_branch.state()["nodes"][str(n_hunt)]["collected"],
            h.state()["nodes"][str(n_hunt)]["collected"],
        )
        self.assertGreater(
            h_branch.state()["nodes"][str(n_hunt)]["decayed"],
            h.state()["nodes"][str(n_hunt)]["decayed"],
        )
        # Ensure pair copy was untouched by advancing w_branch/h_branch.
        self.assertEqual(w_pair.tick, 26)
        audit_economy(w)
        h.audit(w)
        audit_economy(w_branch)
        h_branch.audit(w_branch)

        # Mid-tick snapshot (after work(), before finish()) also replays identically.
        w_mid = World(Grid.plain(20, 14), [Slot(1)], rules=self.rules, hz=4)
        vm = w_mid.spawn(1, "villager", (6, 6))
        nm = w_mid.resource("food", (6.5, 6), 50)
        hm = Harvest(self.cfg)
        hm.register(w_mid, w_mid.nodes[nm], "hunt")
        w_mid.tick += 1
        base = round(self.rules.rates["food"] * MICRO)
        hm.work(w_mid, w_mid.units[vm], w_mid.nodes[nm], base)
        mid_json = json.dumps(hm.state(), allow_nan=False)
        hm_restored = Harvest.from_state(self.cfg, json.loads(mid_json))
        w_mid_copy = w_mid.fork()
        hm.finish(w_mid)
        hm_restored.finish(w_mid_copy)
        self.assertEqual(hm.state(), hm_restored.state())

    def test_node_structure_unchanged_and_fog_of_war_preserved(self):
        self.assertEqual(
            tuple(f.name for f in fields(Node)),
            ("id", "kind", "pos", "amount", "medium", "farm"),
        )
        w = World(Grid.plain(48, 20), [Slot(1), Slot(2)], rules=self.rules, hz=4, limit_s=120)
        scout = w.spawn(1, "scout", (5, 10))
        enemy_worker = w.spawn(2, "villager", (40, 10))
        enemy_farm = w.spawn(2, "farm", (42, 10))
        visible_berry = w.resource("food", (7, 10), 100)
        hidden_hunt = w.resource("food", (40.5, 10), 90)

        before_view_1 = w.observe(1)
        h = Harvest(self.cfg)
        h.register(w, w.nodes[visible_berry], "berry")
        h.register(w, w.nodes[hidden_hunt], "hunt")
        h.register(w, w.nodes[w.units[enemy_farm].resource_id], "farm")

        # Registering hidden nodes must NOT alter player 1's View or reveal hidden sources.
        self.assertEqual(w.observe(1), before_view_1)
        self.assertEqual(h.observed_sources(w, 1), {-1: "berry"})
        self.assertEqual(len(w.observe(1).resources), 1)

        # Enemy starts harvesting & decaying hidden_hunt in fog of war.
        advance_with_harvest(
            w,
            h,
            {2: [Order(enemy_worker, "gather", w.resource_handle(2, hidden_hunt))]},
            until=15.0,
        )
        self.assertLess(w.nodes[hidden_hunt].amount, 90)
        # Player 1 still knows NOTHING about hidden_hunt or enemy_farm.
        self.assertEqual(h.observed_sources(w, 1), {-1: "berry"})
        self.assertEqual(len(w.observe(1).resources), 1)

        # Player 1 scouts east until hidden_hunt enters sight, then retreats.
        advance_with_harvest(w, h, {1: [Order(scout, "move", point=(33, 10))]}, until=34.0)
        self.assertIn(-2, h.observed_sources(w, 1))
        self.assertEqual(h.observed_sources(w, 1)[-2], "hunt")
        seen_amount = next(r[3] for r in w.observe(1).resources if r[0] == -2)
        self.assertEqual(seen_amount, w.nodes[hidden_hunt].amount)

        # Retreat out of sight; enemy stops harvesting while carcass continues decaying.
        advance_with_harvest(
            w,
            h,
            {1: [Order(scout, "move", point=(5, 10))], 2: [Order(enemy_worker, "idle")]},
            until=55.0,
        )
        self.assertLess(w.nodes[hidden_hunt].amount, seen_amount)
        # Player 1 must still only see stale last-observed amount, never live hidden decay!
        stale_amount = next(r[3] for r in w.observe(1).resources if r[0] == -2)
        self.assertEqual(stale_amount, seen_amount)
        audit_economy(w)
        h.audit(w)

    def test_farm_renewal_and_destruction_conservation(self):
        rules_data = self.rules.export()
        rules_data["supplies"]["farm"] = ["food", 4]
        small_farm_rules = Rules.from_dict(rules_data)
        w = World(
            Grid.plain(32, 18),
            [Slot(1, stock=(0, 120, 0, 0)), Slot(2)],
            rules=small_farm_rules,
            hz=4,
            limit_s=120,
        )
        w.spawn(1, "town_center", (4, 8))
        w.spawn(1, "mill", (10, 9))
        field = w.spawn(1, "farm", (13, 9))
        worker = w.spawn(1, "villager", (13, 9))
        nid = w.units[field].resource_id

        h = Harvest(self.cfg)
        h.register(w, w.nodes[nid], "farm")

        advance_with_harvest(w, h, {1: [Order(worker, "gather", w.resource_handle(1, nid))]}, until=25.0)
        self.assertEqual(w.nodes[nid].amount, 0)
        self.assertEqual(w.players[1].stock[0], 4)
        h.audit(w)

        # Renew farm and harvest 2 units, then destroy farm and reconcile destroyed balance.
        advance_with_harvest(w, h, {1: [Order(worker, "renew", field)]}, until=47.0)
        self.assertGreater(w.nodes[nid].amount, 0)
        remaining_before_kill = w.nodes[nid].amount
        w.kill(w.units[field], 0)
        h.on_destroy(w, w.nodes[nid], remaining_before_kill)
        self.assertEqual(w.nodes[nid].amount, 0)
        audit_economy(w)
        h.audit(w)

    def test_illegal_configs_and_runtime_guards(self):
        valid_src = {"kind": "food", "medium": "land", "gatherers": ["villager"], "rate_multiplier": 1.0}

        bad_configs = [
            None,
            [],
            "sim.harvest.v1",
            {},
            {"schema": "sim.harvest.v2", "sources": {}},
            {"schema": "sim.harvest.v1", "sources": {}, "extra": 1},
            {"schema": "sim.harvest.v1", "label": "", "sources": {}},
            {"schema": "sim.harvest.v1", "sources": []},
            {"schema": "sim.harvest.v1", "sources": {"": valid_src}},
            {"schema": "sim.harvest.v1", "sources": {"a": "bad"}},
            {"schema": "sim.harvest.v1", "sources": {"a": {**valid_src, "unknown": 1}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"medium": "land"}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "kinds": ["food"]}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "oil"}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kinds": []}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kinds": ["food", "food"]}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "medium": "air"}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "gatherers": []}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "gatherers": ["villager", "villager"]}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "gatherers": [""]}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "prep_seconds": -1}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "prep_seconds": nan}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "prep_seconds": True}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "rate_multiplier": 0}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "rate_multiplier": -0.5}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "rate_multiplier": inf}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "rate_multiplier": True}}},
            {
                "schema": "sim.harvest.v1",
                "sources": {
                    "a": {
                        "kind": "food",
                        "gatherers": ["villager"],
                        "gatherer_multipliers": {"fishing_ship": 1.2},
                    }
                },
            },
            {
                "schema": "sim.harvest.v1",
                "sources": {"a": {"kind": "food", "gatherer_multipliers": {"villager": 0}}},
            },
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "decay_start": "never"}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "decay_start": "on_extract", "decay_rate": 0.5}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "decay_rate": -0.1}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "decay_start": "none", "decay_rate": 0.2}}},
            {"schema": "sim.harvest.v1", "sources": {"a": {"kind": "food", "decay_start": "after_prep", "decay_rate": 0}}},
        ]
        for bad in bad_configs:
            with self.subTest(bad=bad):
                self.assertRaises(ValueError, Harvest, bad)

        # Runtime guards on register, work, finish idempotency, and load_state atomicity.
        w = World(Grid.plain(24, 18, water_y=12), [Slot(1)], rules=self.rules, hz=4)
        v = w.spawn(1, "villager", (5, 5))
        nid = w.resource("food", (6, 5), 40)
        wood_id = w.resource("wood", (7, 5), 40)
        water_id = w.resource("food", (6, 14), 40, medium="water")
        h = Harvest(self.cfg)

        self.assertRaises(ValueError, h.register, w, nid, "berry")  # int instead of Node
        self.assertRaises(ValueError, h.register, w, Node(-999, "food", (1, 1), 10, "land"), "berry")
        self.assertRaises(ValueError, h.register, w, w.nodes[nid], "unknown_src")
        self.assertRaises(ValueError, h.register, w, w.nodes[wood_id], "berry")  # kind mismatch
        self.assertRaises(ValueError, h.register, w, w.nodes[water_id], "berry")  # medium mismatch
        h.register(w, w.nodes[nid], "hunt")
        self.assertRaises(ValueError, h.register, w, w.nodes[nid], "hunt")  # duplicate register

        # Invalid base values.
        for bad_base in (-1, 1.5, True, "100"):
            self.assertRaises(ValueError, h.work, w, w.units[v], w.nodes[nid], bad_base)

        # Caller mutating config dict after Harvest construction does not mutate Harvest.
        mutable_cfg = deepcopy(self.cfg)
        h_iso = Harvest(mutable_cfg)
        mutable_cfg["sources"]["berry"]["rate_multiplier"] = 99.0
        self.assertEqual(h_iso.sources["berry"].rate_multiplier, 0.9)

        # finish(w) idempotent within same tick.
        w.tick = 1
        h.work(w, w.units[v], w.nodes[nid], round(self.rules.rates["food"] * MICRO))
        e1 = h.finish(w)
        state_after_first = h.state()
        e2 = h.finish(w)
        self.assertEqual(e2, ())
        self.assertEqual(h.state(), state_after_first)
        self.assertIsInstance(e1, tuple)

        # load_state rejects mismatched fingerprint and corrupted states atomically.
        other_cfg = deepcopy(self.cfg)
        other_cfg["sources"]["berry"]["rate_multiplier"] = 0.8
        h_other = Harvest(other_cfg)
        self.assertRaises(ValueError, h_other.load_state, h.state())
        self.assertEqual(h_other.state()["nodes"], {})

        bad_states = [
            None,
            {},
            {**h.state(), "schema": "sim.harvest.state.v9"},
            {**h.state(), "extra": 1},
            {**h.state(), "last_finish_tick": -1},
            {**h.state(), "nodes": []},
        ]
        corrupt_node = h.state()
        corrupt_node["nodes"][str(nid)]["collected"] = 5  # disagrees with collected_by_owner={}
        bad_states.append(corrupt_node)
        corrupt_pair = h.state()
        corrupt_pair["nodes"][str(nid)]["prep_left"] = [1, 0]  # zero denominator
        bad_states.append(corrupt_pair)
        for bad_st in bad_states:
            with self.subTest(bad_state=bad_st):
                self.assertRaises(ValueError, Harvest.from_state, self.cfg, bad_st)

    def test_asymmetric_multiplayer_shared_node_and_audit_mismatch_detection(self):
        # Asymmetric 2v1 setup: seats 1 & 2 (team 1) vs seat 3 (solo) sharing a decaying hunt node.
        w = World(
            Grid.plain(32, 20),
            [Slot(1, team=1), Slot(2, team=1), Slot(3)],
            rules=self.rules,
            hz=4,
            limit_s=150,
        )
        w.spawn(1, "town_center", (5, 5))
        w.spawn(2, "town_center", (5, 14))
        w.spawn(3, "town_center", (26, 10))
        u1 = w.spawn(1, "villager", (14.5, 9.5))
        u2 = w.spawn(2, "villager", (14.5, 10.5))
        u3 = w.spawn(3, "villager", (15.5, 10.0))
        carcass = w.resource("food", (15.0, 10.0), 12)

        h = Harvest(self.cfg)
        h.register(w, w.nodes[carcass], "hunt")
        intents = {
            1: [Order(u1, "gather", w.resource_handle(1, carcass))],
            2: [Order(u2, "gather", w.resource_handle(2, carcass))],
            3: [Order(u3, "gather", w.resource_handle(3, carcass))],
        }
        _issue_with_harvest(w, h, intents)
        for _ in range(240):
            step_with_harvest(w, h)
            self.assertGreaterEqual(w.nodes[carcass].amount, 0)

        self.assertEqual(w.nodes[carcass].amount, 0)
        st = h.state()["nodes"][str(carcass)]
        total_delivered = sum(w.players[k].stock[0] for k in (1, 2, 3))
        self.assertEqual(total_delivered, st["collected"])
        self.assertEqual(st["collected"] + st["decayed"], 12)
        self.assertEqual(sum(st["collected_by_owner"].values()), st["collected"])
        audit_economy(w)
        h.audit(w)

        # Verify audit() catches unrecorded host deductions or negative balances.
        w_bad = World(Grid.plain(16, 16), [Slot(1)], rules=self.rules, hz=4)
        n_bad = w_bad.resource("food", (5, 5), 10)
        h_bad = Harvest(self.cfg)
        h_bad.register(w_bad, w_bad.nodes[n_bad], "berry")
        w_bad.nodes[n_bad].amount -= 1  # host forgot on_collect
        self.assertRaises(AssertionError, h_bad.audit, w_bad)
        w_bad.nodes[n_bad].amount = -1
        self.assertRaises(AssertionError, h_bad.audit, w_bad)

    def test_json_file_load_and_all_default_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harvest.json"
            path.write_text(json.dumps(self.cfg, indent=2), encoding="utf8")
            h = Harvest.load(path)

        self.assertEqual(h.fingerprint, Harvest(self.cfg).fingerprint)
        w = World(Grid.plain(32, 24, water_y=16), [Slot(1)], rules=self.rules, hz=4)
        farm_u = w.spawn(1, "farm", (8, 8))
        pairs = [
            (w.resource("food", (4, 4), 100), "berry"),
            (w.units[farm_u].resource_id, "farm"),
            (w.resource("food", (6, 4), 100), "herd"),
            (w.resource("food", (8, 4), 140), "hunt"),
            (w.resource("food", (6, 17), 120, medium="water"), "shore_fish"),
            (w.resource("food", (10, 19), 200, medium="water"), "deep_fish"),
            (w.resource("wood", (12, 4), 100), "forest"),
            (w.resource("gold", (14, 4), 800), "gold_vein"),
            (w.resource("stone", (16, 4), 350), "stone_vein"),
        ]
        for nid, src in pairs:
            h.register(w, w.nodes[nid], src)
            self.assertEqual(h.source(nid), src)
        h.audit(w)

    def test_markdown_json_example_matches_default_config(self):
        doc = (Path(__file__).resolve().parents[1] / "harvest.md").read_text(encoding="utf8")
        block = doc.split("```json\n", 1)[1].split("```", 1)[0]
        example = json.loads(block)
        self.assertEqual(example, default_config())
        self.assertEqual(Harvest(example).fingerprint, Harvest(default_config()).fingerprint)
        # default_config() hands out an independent copy each time.
        cfg = default_config()
        cfg["sources"].clear()
        self.assertIn("hunt", default_config()["sources"])

    def test_cooperative_prep_is_person_seconds_and_decay_starts_when_prep_ends(self):
        cfg = {
            "schema": "sim.harvest.v1",
            "sources": {
                "game": {
                    "kind": "food",
                    "gatherers": ["villager"],
                    "prep_seconds": 2.0,
                    "decay_start": "after_prep",
                    "decay_rate": 1.0,
                },
            },
        }

        def run(workers: int):
            w = World(Grid.plain(20, 12), [Slot(1)], rules=self.rules, hz=4)
            us = [w.spawn(1, "villager", (6 + 0.2 * i, 6)) for i in range(workers)]
            nid = w.resource("food", (6.5, 6), 50)
            h = Harvest(cfg)
            h.register(w, w.nodes[nid], "game")
            hd = w.resource_handle(1, nid)
            advance_with_harvest(w, h, {1: [Order(u, "gather", hd) for u in us]}, until=1.0)
            return w, h, nid

        w1, h1, n1 = run(1)
        row = h1.state()["nodes"][str(n1)]
        self.assertEqual(row["prep_left"], [1, 1])
        self.assertFalse(row["decay_active"])

        w2, h2, n2 = run(2)
        row = h2.state()["nodes"][str(n2)]
        self.assertEqual(row["prep_left"], [0, 1])
        self.assertTrue(row["decay_active"])
        self.assertEqual(row["decay_started_tick"], 4)
        # Prep ended exactly at the tick boundary, so no decay is charged yet.
        self.assertEqual(row["decay_acc"], [0, 1])
        self.assertEqual(w2.nodes[n2].amount, 50)
        advance_with_harvest(w2, h2, until=3.0)
        self.assertEqual(h2.state()["nodes"][str(n2)]["decayed"], 2)
        h2.audit(w2)

    def test_load_state_rejects_inconsistent_rows_and_clears_stale_skip(self):
        cfg = {
            "schema": "sim.harvest.v1",
            "sources": {
                "game": {"kind": "food", "prep_seconds": 1.0, "decay_start": "after_prep", "decay_rate": 0.5},
                "rot": {"kind": "food", "decay_start": "on_register", "decay_rate": 0.5},
            },
        }
        w = World(Grid.plain(20, 12), [Slot(1)], rules=self.rules, hz=4)
        n_game = w.resource("food", (6.5, 6), 30)
        n_rot = w.resource("food", (8.5, 6), 30)
        h = Harvest(cfg)
        h.register(w, w.nodes[n_game], "game")
        h.register(w, w.nodes[n_rot], "rot")
        self.assertEqual(h.state()["nodes"][str(n_rot)]["skip_decay_tick"], 0)
        step_with_harvest(w, h)
        self.assertIsNone(h.state()["nodes"][str(n_rot)]["skip_decay_tick"])
        Harvest.from_state(cfg, h.state())  # consistent state loads

        def corrupt(field, value, node=n_game):
            st = h.state()
            st["nodes"][str(node)][field] = value
            return st

        bad = [
            corrupt("prep_left", [2, 1]),  # more than configured prep
            corrupt("decay_acc", [1, 1]),  # whole units must have been charged
            corrupt("tick_decay_armed", True),  # armed without a work call
            corrupt("tick_work_calls", 2),  # calls without a work tick
            corrupt("decay_active", True),  # active without a start tick
            corrupt("depleted", True),  # depleted without a tick
            corrupt("decay_started_tick", None, n_rot),
        ]
        for st in bad:
            with self.subTest(state=st["nodes"]):
                self.assertRaises(ValueError, Harvest.from_state, cfg, st)


if __name__ == "__main__":
    unittest.main()
