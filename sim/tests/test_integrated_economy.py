"""World-level integration of Construction and Harvest through ``World(systems=...)``.

Everything runs through the real World.issue / step / advance, scenario.reset, Session
dumps/loads and economy.audit. Without settings the engine must stay byte-identical to the
pre-integration kernel: LEGACY holds digests recorded on the merge commit before wiring.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
import json
import unittest

from sim import Grid, Order, Rules, Slot, World, reset
from sim.economy import audit
from sim.harvest import Harvest, default_config
from sim.model import SystemsView, View
from sim.rules import digest
from sim.run import report
from sim.session import Session

# Recorded on 10623b8 (all four feature branches merged, no integration code yet).
LEGACY = {
    "checksum": "49bf3a56ec3d3ddba1623fa780209eed689802ae0224adf81f9dac56dab2f21d",
    "events": "c2bae32c81d6dccef7ffe18ed860f94ea5298dd2b1fbb2e52f2a445f1eb07397",
    "report": "5d2e7da858733703187250c14860277fc1ef99a6c1e2bb5cb4b5cbb587acbcfd",
    "views": {
        "1": "af72387e59b65de5d57ced6345e8d56c3d2c059c5c470d2828785f82a744ebf8",
        "2": "e739c153eca823590db6111faee9f605c1a88e0bd56dd8970992a589e479674a",
    },
    "result": "1063d024c125d8337299786a80b49727c8cf282316d05df614a326d66fa6fdfb",
    "session": "d331be27e8b373195823f93f23a0157a8ebee1dc79bfacd0a8e16564e0683788",
}


def legacy_world(systems):
    w = World(Grid.plain(32, 20), [Slot(1, stock=(200, 200, 50, 0)), Slot(2, stock=(100, 100, 50, 0))],
              hz=4, limit_s=60, systems=systems)
    tc1 = w.spawn(1, "town_center", (4, 4))
    w.spawn(2, "town_center", (28, 16))
    v1, v2, v3 = (w.spawn(1, "villager", (7.5 + i, 6.5)) for i in range(3))
    farm = w.spawn(1, "farm", (10, 10))
    berry = w.resource("food", (9.5, 3.5), 40)
    wood = w.resource("wood", (12.5, 6.5), 60)
    m1 = w.spawn(1, "militia", (16.5, 10.5))
    m2 = w.spawn(2, "militia", (19.5, 10.5))
    w.spawn(2, "villager", (25.5, 14.5))
    w.issue({1: [Order(v1, "gather", w.resource_handle(1, berry)),
                 Order(v2, "gather", w.resource_handle(1, wood)),
                 Order(v3, "build", 0, (8.0, 9.0), "house"),
                 Order(tc1, "train", item="villager"),
                 Order(m1, "attack", w.contact_id(1, m2) or 0)],
             2: [Order(m2, "attack", w.contact_id(2, m1) or 0)]})
    w.advance(until=20)
    w.issue({1: [Order(v3, "gather", w.resource_handle(1, w.units[farm].resource_id))]})
    w.advance(until=60)
    return w


def legacy_digests(systems=None):
    w = legacy_world(systems)
    out = dict(checksum=w.checksum(), events=digest(w.events), report=digest(report(w)),
               views={str(k): digest(asdict(w.observe(k))) for k in w.players},
               result=digest(w.result()))
    scenario = {"schema": "sim.scenario.v1", "map": {"width": 24, "height": 16}, "limit_s": 30,
                "slots": [{"id": 1}, {"id": 2}],
                "units": [{"label": "tc", "owner": 1, "kind": "town_center", "pos": [4, 4]},
                          {"label": "v", "owner": 1, "kind": "villager", "pos": [7.5, 6.5]},
                          {"label": "e", "owner": 2, "kind": "villager", "pos": [20.5, 12.5]}],
                "nodes": [{"label": "b", "kind": "food", "pos": [9.5, 6.5], "amount": 30}],
                "orders": [{"owner": 1, "actor": "v", "verb": "gather", "target": "b"}]}
    if systems is not None:
        scenario["systems"] = systems
    s = Session.scenario(scenario, manual=[1, 2])
    for _ in range(5):
        s.step({1: [], 2: []})
    out["session"] = Session.loads(s.dumps(), expected=s.checksum).checksum
    return out


def small_farm_rules(amount=4):
    data = Rules.load().export()
    data["supplies"]["farm"] = ["food", amount]
    return Rules.from_dict(data)


def ids(receipts):
    return [reason for _, _, reason in receipts]


class DefaultEngine(unittest.TestCase):
    def test_no_settings_keeps_pre_integration_digests(self):
        self.assertEqual(legacy_digests(None), LEGACY)
        empty = legacy_digests({})
        # {} is recorded in the session spec, so only the recording digest differs.
        self.assertEqual({k: v for k, v in empty.items() if k != "session"},
                         {k: v for k, v in LEGACY.items() if k != "session"})

    def test_disabled_modules_are_none_and_views_stay_plain(self):
        w = World(Grid.plain(12, 12), [Slot(1)])
        for name in ("construction", "harvest", "objectives", "battlefield"):
            self.assertIsNone(getattr(w, name))
        self.assertIs(type(w.observe(1)), View)
        with self.assertRaises(ValueError):
            w.resource("food", (3.5, 3.5), 10, source="berry")
        self.assertEqual(w.nodes, {})
        # New verbs are unknown to the original engine.
        v = w.spawn(1, "villager", (5.5, 5.5))
        self.assertEqual(ids(w.issue({1: [Order(v, "repair", v), Order(v, "heal", v)]})),
                         ["conflict", "conflict"])
        self.assertEqual(ids(w.issue({1: [Order(v, "take_relic", 1)]})), ["unknown"])


class Configuration(unittest.TestCase):
    def test_empty_configs_select_module_defaults(self):
        w = World(Grid.plain(16, 16), [Slot(1)],
                  systems={"construction": {}, "harvest": {}, "objectives": None, "battlefield": {}})
        self.assertEqual(w.harvest.fingerprint, Harvest(default_config()).fingerprint)
        self.assertEqual(dict(w.harvest.farm_sources), {})
        self.assertIs(w.construction, w.systems.construction)
        self.assertIs(w.objectives, w.systems.objectives)
        self.assertEqual(w.battlefield.state(), {})
        # Objectives alone bring the default endgame, so goals are always settled.
        self.assertIn("endgame", w.systems.modules)
        view = w.observe(1)
        self.assertIsInstance(view, SystemsView)
        self.assertEqual(view.modules, tuple(w.systems.modules))
        self.assertEqual(view.harvest_sources, ())

    def test_invalid_configs_raise_and_are_never_read_as_paths(self):
        bad = [
            {"harvest": "harvest.json"},
            {"construction": "construction.json"},
            {"objectives": ["sites"]},
            {"battlefield": 1},
            {"harvest": {"schema": "sim.harvest.v1", "sources": {"x": {"kind": "oil"}}}},
            {"harvest": {"farm_sources": {"farm": "nowhere"}}},
            {"harvest": {"farm_sources": {"house": "farm"}}},        # not a supply structure
            {"harvest": {"farm_sources": {"farm": "forest"}}},       # supplies food, not wood
            {"harvest": {"farm_sources": ["farm"]}},
            {"construction": {"extra_builder_rate": 2}},
            {"objectives": {"relics": [{"id": 1, "pos": [3.0, 14.5]}],
                            "relic_rules": {"carriers": ["villager"], "depositories": ["town_center"]}}},
            {"battlefield": {"healers": {"monk": {"range": -1}}}},
            {"unknown_module": {}},
        ]
        grid = Grid.plain(16, 16, water_y=12)
        for systems in bad:
            with self.subTest(systems=systems):
                with self.assertRaises(ValueError):
                    World(grid, [Slot(1)], systems=systems)


class Resources(unittest.TestCase):
    def world(self, **kw):
        return World(Grid.plain(24, 16, water_y=12), [Slot(1), Slot(2)],
                     systems={"harvest": {"farm_sources": {"farm": "farm"}}}, **kw)

    def test_source_is_validated_before_the_node_exists(self):
        w = self.world()
        before = (dict(w.nodes), w._next_node, w.harvest.state())
        for kwargs in ({"source": "nowhere"}, {"source": "forest"},          # kind mismatch
                       {"source": "deep_fish"}, {"source": 3}):               # medium, type
            with self.subTest(**kwargs):
                with self.assertRaises(ValueError):
                    w.resource("food", (4.5, 4.5), 30, **kwargs)
                self.assertEqual((dict(w.nodes), w._next_node, w.harvest.state()), before)
        berry = w.resource("food", (4.5, 4.5), 30, source="berry")
        plain = w.resource("food", (6.5, 4.5), 30)
        fish = w.resource("food", (6.5, 14.5), 30, medium="water", source="deep_fish")
        self.assertEqual((w.harvest.source(berry), w.harvest.source(plain), w.harvest.source(fish)),
                         ("berry", None, "deep_fish"))
        farm = w.spawn(1, "farm", (10, 4))
        self.assertEqual(w.harvest.source(w.units[farm].resource_id), "farm")
        w.harvest.audit(w)

    def test_scenario_nodes_accept_a_source(self):
        scenario = {"schema": "sim.scenario.v1", "map": {"width": 20, "height": 12},
                    "slots": [{"id": 1}], "systems": {"harvest": {}},
                    "units": [{"label": "v", "owner": 1, "kind": "villager", "pos": [5.5, 5.5]}],
                    "nodes": [{"label": "deer", "kind": "food", "pos": [6.5, 5.5], "amount": 40,
                               "source": "hunt"},
                              {"label": "bush", "kind": "food", "pos": [9.5, 5.5], "amount": 40}],
                    "orders": [{"owner": 1, "actor": "v", "verb": "gather", "target": "deer"}]}
        w = reset(scenario)
        sources = sorted(w.harvest.source(n) for n in w.nodes if w.harvest.source(n))
        self.assertEqual(sources, ["hunt"])
        bad = deepcopy(scenario)
        bad["nodes"][0]["source"] = "gold_vein"
        with self.assertRaises(ValueError):
            reset(bad)
        no_harvest = deepcopy(scenario)
        del no_harvest["systems"]
        with self.assertRaises(ValueError):
            reset(no_harvest)

    def test_unregistered_nodes_gather_exactly_as_before(self):
        def run(systems):
            w = World(Grid.plain(20, 12), [Slot(1)], systems=systems, limit_s=200)
            w.spawn(1, "town_center", (3, 3))
            v = w.spawn(1, "villager", (7.5, 6.5))
            n = w.resource("food", (8.5, 6.5), 25)
            w.issue({1: [Order(v, "gather", w.resource_handle(1, n))]})
            w.advance(until=90)
            audit(w)
            return w.players[1].stock, w.nodes[n].amount, [e for e in w.events if e["event"] != "spawn"]

        self.assertEqual(run(None), run({"harvest": {}}))


class Gathering(unittest.TestCase):
    def test_last_units_race_across_three_seats(self):
        w = World(Grid.plain(30, 20), [Slot(1, team=1), Slot(2, team=1), Slot(3)], limit_s=300,
                  systems={"harvest": {}})
        for k, pos in ((1, (5, 5)), (2, (5, 15)), (3, (25, 10))):
            w.spawn(k, "town_center", pos)
        berry = w.resource("food", (15.5, 10.5), 3, source="berry")
        deer = w.resource("food", (15.5, 12.5), 9, source="hunt")
        workers = {k: [w.spawn(k, "villager", (14.5 + 0.4 * i, 9.5 + 0.3 * k)) for i in range(2)]
                   for k in (1, 2, 3)}
        w.issue({k: [Order(u, "gather", w.resource_handle(k, berry)) for u in us]
                 for k, us in workers.items()})
        for _ in range(400):
            w.step()
            self.assertGreaterEqual(w.nodes[berry].amount, 0)
            audit(w)
        row = w.harvest.state()["nodes"][str(berry)]
        self.assertEqual(w.nodes[berry].amount, 0)
        self.assertEqual(row["collected"], 3)
        self.assertEqual(sum(row["collected_by_owner"].values()), 3)
        self.assertEqual(sum(w.players[k].stock[0] for k in (1, 2, 3)), 3)
        self.assertEqual(sum(1 for e in w.events if e["event"] == "harvest_depleted"
                             and e["actor"] == berry), 1)
        # A decaying carcass: what rots is never delivered, and nothing goes negative.
        w.issue({k: [Order(u, "gather", w.resource_handle(k, deer)) for u in us]
                 for k, us in workers.items()})
        while w.nodes[deer].amount or any(w.units[u].cargo for us in workers.values() for u in us):
            w.step()
            self.assertGreaterEqual(w.nodes[deer].amount, 0)
        row = w.harvest.state()["nodes"][str(deer)]
        self.assertEqual(row["collected"] + row["decayed"], 9)
        self.assertEqual(sum(w.players[k].stock[0] for k in (1, 2, 3)), 3 + row["collected"])
        audit(w)

    def test_source_rules_admit_gatherers_without_reading_unseen_stock(self):
        w = World(Grid.plain(20, 16, water_y=10), [Slot(1), Slot(2)], limit_s=200,
                  systems={"harvest": {}})
        w.spawn(1, "dock", (6.5, 11.5))
        v = w.spawn(1, "villager", (8.5, 9.5))
        ship = w.spawn(1, "fishing_ship", (9.5, 12.5))
        shore = w.resource("food", (8.5, 10.5), 20, medium="water", source="shore_fish")
        deep = w.resource("food", (12.5, 13.5), 20, medium="water", source="deep_fish")
        hs, hd = w.resource_handle(1, shore), w.resource_handle(1, deep)
        # Shore fish admits a villager from land; deep fish only boats.
        self.assertEqual(ids(w.issue({1: [Order(v, "gather", hs), Order(ship, "gather", hd)]})), ["", ""])
        self.assertEqual(ids(w.issue({1: [Order(v, "gather", hd)]})), ["unknown_resource"])
        # Gathering admission never depends on the referee's live amount.
        w.nodes[deep].amount = 1
        self.assertEqual(ids(w.issue({1: [Order(ship, "gather", hd)]})), [""])

    def test_field_sources_collect_renew_and_destroy_once(self):
        w = World(Grid.plain(24, 16), [Slot(1, stock=(0, 300, 0, 0)), Slot(2)], rules=small_farm_rules(),
                  victory="conquest", limit_s=400,
                  systems={"harvest": {"farm_sources": {"farm": "farm"}}, "construction": {},
                           "endgame": {"resign": {"mode": "remove"}}})
        w.spawn(1, "town_center", (4, 4))
        w.spawn(2, "town_center", (20, 12))
        w.spawn(1, "mill", (10, 8))
        field = w.spawn(1, "farm", (13, 8))
        node = w.units[field].resource_id
        v = w.spawn(1, "villager", (13.5, 8.5))
        w.issue({1: [Order(v, "gather", w.resource_handle(1, node))]})
        while w.nodes[node].amount:
            w.step()
        w.advance(until=w.time + 5)
        self.assertEqual(w.players[1].stock[0], 4)
        self.assertEqual(ids(w.issue({1: [Order(v, "renew", field)]})), [""])
        self.assertEqual(w.construction.state()["sites"][str(field)]["paid"], [0, 60, 0, 0])
        while w.units[field].renewing:
            w.step()
        row = w.harvest.state()["nodes"][str(node)]
        self.assertEqual((row["renewed"], w.nodes[node].amount), (4, 4))
        self.assertNotIn(str(field), w.construction.state()["sites"])
        w.advance(until=w.time + 3)
        audit(w)
        # Resignation removes the field through economy.on_death: its stock is lost once.
        self.assertEqual(ids(w.issue({1: [Order(v, "resign")]})), [""])
        w.step()
        row = w.harvest.state()["nodes"][str(node)]
        self.assertEqual(w.nodes[node].amount, 0)
        self.assertGreater(row["destroyed"], 0)
        self.assertEqual(row["collected"] + row["destroyed"], 4 + 4)
        # Depleted once by gathering; destruction is booked as "destroyed", not as a new depletion.
        self.assertEqual(sum(1 for e in w.events if e["event"] == "harvest_depleted"
                             and e["actor"] == node), 1)
        self.assertEqual(w.outcome["winners"], [2])
        audit(w)


class Building(unittest.TestCase):
    def test_foundations_need_buildable_ground(self):
        rows = ["............"] * 4 + ["....==......"] * 2 + ["............"] * 6
        for systems in (None, {"construction": {}}):
            with self.subTest(systems=systems):
                w = World(Grid(rows), [Slot(1, stock=(0, 500, 0, 0))], systems=systems)
                w.grid.set_forest([(9, 8)])
                v = w.spawn(1, "villager", (6.5, 7.5))
                w.spawn(1, "farm", (3, 10))
                stock = list(w.players[1].stock)
                for point in ((5.0, 5.0), (9.0, 8.0), (3.0, 10.0)):  # shallows, forest, field
                    self.assertEqual(ids(w.issue({1: [Order(v, "build", 0, point, "house")]})),
                                     ["occupied"])
                self.assertEqual(w.players[1].stock, stock)
                self.assertEqual(ids(w.issue({1: [Order(v, "build", 0, (7.0, 9.0), "house")]})), [""])
                audit(w)

    def build_world(self, workers, systems):
        w = World(Grid.plain(24, 16), [Slot(1, stock=(0, 200, 0, 0)), Slot(2)], systems=systems)
        w.spawn(2, "scout", (14.5, 9.5))  # watches the site
        us = [w.spawn(1, "villager", (8.5 + i, 10.5)) for i in range(workers)]
        far = w.spawn(1, "villager", (2.5, 2.5))
        w.issue({1: [Order(us[0], "build", 0, (10.0, 8.0), "house")]})
        site = next(u for u in w.units.values() if u.kind == "house")
        w.issue({1: [Order(u, "finish", site.id) for u in us[1:]] + [Order(far, "finish", site.id)]})
        return w, us, far, site

    def test_many_builders_share_a_house_and_only_real_work_is_seen(self):
        w, us, far, site = self.build_world(3, {"construction": {}})
        self.assertEqual(w.construction.state()["sites"][str(site.id)]["paid"], [0, 25, 0, 0])
        seen_far = False
        steps = 0
        while site.builders_needed:
            w.step()
            steps += 1
            seen = w.players[2].work_seen
            seen_far |= far in seen and w.construction.working(w, w.units[far], site) is False
            if site.builders_needed:  # completion clears the site's progress record
                for uid in seen:
                    self.assertTrue(w.construction.working(w, w.units[uid], site))
        self.assertFalse(seen_far)
        self.assertEqual(w.players[1].housing, 5)
        self.assertNotIn(str(site.id), w.construction.state()["sites"])
        alone, _, _, single = self.build_world(1, {"construction": {}})
        alone_steps = 0
        while single.builders_needed:
            alone.step()
            alone_steps += 1
        self.assertLess(steps, alone_steps)
        audit(w)
        audit(alone)

    def test_cancel_build_refunds_remaining_work_and_releases_workers(self):
        w, us, far, site = self.build_world(1, {"construction": {}})
        while site.builders_needed > 50 or not site.builders_needed:
            w.step()
        remaining = site.builders_needed
        self.assertEqual(ids(w.issue({1: [Order(site.id, "cancel_build")]})), [""])
        refund = 25 * remaining // 100
        self.assertEqual(w.players[1].stock[1], 200 - 25 + refund)
        self.assertNotIn(site.id, w.units)
        self.assertTrue(all(w.units[u].order.verb == "idle" for u in us + [far]))
        self.assertEqual(w.construction.state()["sites"], {})
        self.assertEqual(ids(w.issue({1: [Order(site.id, "cancel_build")]})), ["unavailable"])
        self.assertEqual(w.counts["death"], 0)
        w.step()
        audit(w)
        # The freed ground takes a new foundation.
        self.assertEqual(ids(w.issue({1: [Order(us[0], "build", 0, (10.0, 8.0), "house")]})), [""])
        audit(w)

    def test_queue_cancel_and_rally_on_spawn(self):
        w = World(Grid.plain(24, 16), [Slot(1, stock=(200, 0, 0, 0))], systems={"construction": {}})
        tc = w.spawn(1, "town_center", (4, 4))
        r = w.issue({1: [Order(tc, "rally", point=(14.5, 10.5))]})
        self.assertEqual(ids(r), [""])
        w.issue({1: [Order(tc, "train", item="villager")]})
        w.issue({1: [Order(tc, "train", item="villager")]})
        w.issue({1: [Order(tc, "train", item="villager")]})
        self.assertEqual(w.players[1].stock[0], 50)
        self.assertEqual(ids(w.issue({1: [Order(tc, "cancel_job", 1)]})), [""])
        self.assertEqual(w.players[1].stock[0], 100)
        self.assertEqual(len(w.units[tc].queue), 2)
        self.assertEqual(ids(w.issue({1: [Order(tc, "cancel_job", 5)]})), ["invalid_index"])
        audit(w)
        while not any(u.kind == "villager" for u in w.units.values()):
            w.step()
        new = next(u for u in w.units.values() if u.kind == "villager")
        self.assertEqual(new.order, Order(new.id, "move", point=(14.5, 10.5)))
        start = new.pos
        w.advance(until=w.time + 3)
        self.assertLess(abs(new.x - 14.5) + abs(new.y - 10.5), abs(start[0] - 14.5) + abs(start[1] - 10.5))
        audit(w)

    def test_repair_pays_as_it_heals_and_stops_when_the_target_dies(self):
        w = World(Grid.plain(24, 16), [Slot(1, stock=(0, 100, 0, 0))], systems={"construction": {}})
        house = w.spawn(1, "house", (10, 8), hp=200)
        v = w.spawn(1, "villager", (6.5, 8.5))
        self.assertEqual(ids(w.issue({1: [Order(v, "repair", house)]})), [""])
        w.advance(until=8)
        self.assertGreater(w.units[house].hp, 200)
        self.assertLess(w.players[1].stock[1], 100)
        audit(w)
        w.kill(w.units[house], 0)
        self.assertEqual(w.units[v].order.verb, "idle")
        self.assertEqual(w.construction.state()["repair"], {})
        w.step()
        audit(w)


class Recording(unittest.TestCase):
    SCENARIO = {
        "schema": "sim.scenario.v1", "map": {"width": 28, "height": 18}, "limit_s": 120,
        "slots": [{"id": 1, "stock": [100, 200, 0, 0]}, {"id": 2}, {"id": 3, "team": 2}],
        "systems": {"construction": {}, "harvest": {"farm_sources": {"farm": "farm"}}},
        "units": [{"label": "tc", "owner": 1, "kind": "town_center", "pos": [4, 4]},
                  {"label": "a", "owner": 1, "kind": "villager", "pos": [7.5, 6.5]},
                  {"label": "b", "owner": 1, "kind": "villager", "pos": [8.5, 6.5]},
                  {"label": "f", "owner": 1, "kind": "farm", "pos": [12, 10]},
                  {"label": "tc2", "owner": 2, "kind": "town_center", "pos": [24, 14]},
                  {"label": "e", "owner": 2, "kind": "villager", "pos": [21.5, 12.5]},
                  {"label": "x", "owner": 3, "kind": "villager", "pos": [20.5, 4.5]}],
        "nodes": [{"label": "deer", "kind": "food", "pos": [9.5, 4.5], "amount": 40, "source": "hunt"},
                  {"label": "bush", "kind": "food", "pos": [22.5, 10.5], "amount": 20, "source": "berry"}],
        "orders": [{"owner": 1, "actor": "a", "verb": "gather", "target": "deer"},
                   {"owner": 2, "actor": "e", "verb": "gather", "target": "bush"}],
    }

    def test_session_round_trip_rebuilds_modules_and_rejects_bad_addresses(self):
        s = Session.scenario(self.SCENARIO, manual=[1, 2, 3])
        view = s.observe(1)
        self.assertIsInstance(view, SystemsView)
        sources = dict(view.harvest_sources)
        self.assertEqual(sorted(sources.values()), ["farm", "hunt"])
        self.assertTrue(all(h < 0 for h in sources))                   # seat-local handles only
        self.assertNotIn("berry", sources.values())                    # never seen by seat 1
        tc = next(u.id for u in view.own if u.kind == "town_center")
        b = next(u.id for u in view.own if u.kind == "villager" and u.order.verb == "idle")
        enemy = s.observe(2).own[0].id
        with self.assertRaises(ValueError):
            s.step({1: [dict(actor=b, verb="repair", target=enemy)], 2: [], 3: []})
        s.step({1: [dict(actor=b, verb="build", point=[12.0, 4.0], item="house"),
                    dict(actor=tc, verb="rally", point=[10.5, 12.5])], 2: [], 3: []})
        self.assertEqual([r.accepted for r in s.receipts(1)], [True, True])
        s.step({1: [dict(actor=tc, verb="train", item="villager"),
                    dict(actor=tc, verb="train", item="villager")], 2: [], 3: []})
        self.assertEqual([r.reason for r in s.receipts(1)], ["conflict", "conflict"])
        s.step({1: [dict(actor=tc, verb="train", item="villager")], 2: [], 3: []})
        self.assertEqual([r.accepted for r in s.receipts(1)], [True])
        for _ in range(30):
            s.step({1: [], 2: [], 3: []})
        restored = Session.loads(s.dumps(), expected=s.checksum)
        self.assertEqual(restored.checksum, s.checksum)
        self.assertEqual(restored.observe(1), s.observe(1))
        self.assertEqual(restored.referee_report(), s.referee_report())
        middle = Session.loads(s.dumps(), at=12)
        middle.control(manual=(1, 2, 3))
        for _ in range(21):
            middle.step({1: [], 2: [], 3: []})
        self.assertEqual(middle.checksum, s.checksum)

    def test_module_state_is_part_of_the_checksum(self):
        w = reset(self.SCENARIO)
        base = w.checksum()
        twin = reset(self.SCENARIO)
        self.assertEqual(twin.checksum(), base)
        twin.harvest._nodes[next(iter(twin.harvest._nodes))].decay_acc += 1
        self.assertNotEqual(twin.checksum(), base)
        other = deepcopy(self.SCENARIO)
        other["systems"]["construction"] = {"extra_builder_rate": 0.5}
        self.assertNotEqual(reset(other).checksum(), base)
        json.dumps(w.systems.state(), allow_nan=False)

    def test_any_player_count_runs_and_audits(self):
        for seats in (1, 2, 3, 5, 8):
            with self.subTest(seats=seats):
                slots = [Slot(k, team=(k % 2) if seats > 2 else None, stock=(50, 100, 0, 0))
                         for k in range(1, seats + 1)]
                w = World(Grid.plain(16 * seats, 16), slots, limit_s=60,
                          victory="sandbox" if seats == 1 else "conquest",
                          systems={"construction": {}, "harvest": {}})
                orders = {}
                for k in range(1, seats + 1):
                    x = 16 * (k - 1)
                    w.spawn(k, "town_center", (x + 4, 4))
                    v = w.spawn(k, "villager", (x + 8.5, 8.5))
                    n = w.resource("food", (x + 10.5, 8.5), 30, source="berry")
                    orders[k] = [Order(v, "gather", w.resource_handle(k, n))]
                w.issue(orders)
                fork = w.fork()
                w.advance(until=50)
                fork.advance(until=50)
                self.assertEqual(w.checksum(), fork.checksum())
                self.assertTrue(all(p.stock[0] > 50 for p in w.players.values()))
                audit(w)


if __name__ == "__main__":
    unittest.main()
