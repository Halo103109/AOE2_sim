"""Integration checks with real World.issue, movement, queues, payments and completion."""
from copy import deepcopy
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.match import Match, openings, setup
from sim.per import Controller, Seat, for_match, parse
from sim.run import run


class EconomyTests(unittest.TestCase):
    def make(self, source, *, stock=(1000, 1000, 300, 300), age=1, rules=None, **kwargs):
        layout = Grid.plain(40, 30)
        seat = Seat(5, layout.rows, {5: (8, 8), 12: (30, 15)})
        w = World(layout, [Slot(5, age=age, stock=stock), Slot(12)], rules=rules, limit_s=500)
        town = w.spawn(5, "town_center", seat.home)
        ai = Controller(parse(source), seat, rules=w.rules, **kwargs)
        self.addCleanup(audit, w)
        return ai, w, town

    def issue(self, w, ai):
        orders = ai(w.observe(5))
        self.assertEqual(len(orders), len({o.actor for o in orders}))
        receipts = w.issue({5: orders})
        self.assertTrue(all(not reason for _, _, reason in receipts), receipts)
        return orders

    def test_real_housing_foundation_queue_and_stock_debit(self):
        ai, w, town = self.make("""
          (defrule (can-build house) (housing-headroom <= 5) => (build house))
          (defrule (can-train villager) => (train villager))
          (defrule (unit-type-count-total villager == 2)
             (unit-type-count villager == 1) (building-type-count-total house == 1)
             (building-type-count house == 0) (food-amount == 0) (wood-amount == 0)
             => (set-goal 50 1))
          (defrule (true) => (up-get-fact 28 house 51))""", stock=(50, 25, 0, 0))
        worker = w.spawn(5, "villager", (9.5, 11.5))
        orders = self.issue(w, ai)
        self.assertEqual([(o.actor, o.verb) for o in orders], [(worker, "build"), (town, "train")])
        self.assertEqual(ai.goals, {50: 1, 51: 0})
        self.assertEqual(w.observe(5).stock, (0, 0, 0, 0))
        self.assertEqual(next(u.queue for u in w.observe(5).own if u.id == town), ("villager",))
        w.advance(until=60)
        self.assertEqual(w.constructed[5, "house"], 1)
        self.assertEqual(w.produced[5, "villager"], 1)
        self.assertEqual(self.issue(w, ai), ())
        self.assertEqual(ai.goals[51], 1)

    def test_two_producers_and_two_sites_do_not_double_spend(self):
        ai, w, _ = self.make("""
          (defrule (true) => (train villager) (train villager) (train villager))
          (defrule (true) => (build house) (build house) (build house))
        """, stock=(100, 50, 0, 0))
        w.spawn(5, "town_center", (18, 10))
        for n in range(3):
            w.spawn(5, "villager", (7.5+n, 10.5))
        orders = self.issue(w, ai)
        self.assertEqual(len([o for o in orders if o.verb == "train"]), 2)
        self.assertEqual(len({o.point for o in orders if o.verb == "build"}), 2)
        self.assertEqual(len(ai.blocked), 2)
        self.assertEqual(w.observe(5).stock, (0, 0, 0, 0))

    def test_research_locks_foreign_prerequisites_and_advances_in_real_time(self):
        ai, w, town = self.make("""
           (defrule (current-age == dark-age) (can-research feudal-age) => (research feudal-age))
           (defrule (current-age >= feudal-age) (research-completed feudal-age) => (set-goal 12 1))
           (defrule (can-train 38) => (train 38))
        """)
        w.spawn(12, "lumber_camp", (15, 10))
        w.spawn(5, "mill", (7, 15))
        self.assertFalse(self.issue(w, ai))
        w.spawn(5, "lumber_camp", (5, 12))
        w.step()
        self.assertEqual(self.issue(w, ai), (Order(town, "research", item="feudal"),))
        w.advance(until=120)
        self.assertFalse(self.issue(w, ai))
        self.assertNotIn(12, ai.goals)
        w.advance(until=131)
        self.assertFalse(self.issue(w, ai))
        self.assertEqual(ai.goals[12], 1)
        self.assertEqual(w.observe(5).age, 2)

    def test_age_requirement_upgrade_and_queue_reservation(self):
        ai, w, _ = self.make("""
          (defrule (can-research ri-pikeman) => (research ri-pikeman))
          (defrule (can-train spearman) => (train spearman))
          (defrule (can-train 358) => (train 358))
        """, age=3)
        b = w.spawn(5, "barracks", (13.5, 9.5))
        w.spawn(5, "spearman", (13, 14))
        self.assertEqual(self.issue(w, ai), (Order(b, "research", item="pikes"),))
        w.advance(until=40)
        self.assertEqual(self.issue(w, ai), (Order(b, "train", item="pikeman"),))
        w.advance(until=41)
        self.assertFalse(self.issue(w, ai))
        self.assertEqual(sum(u.kind == "pikeman" for u in w.observe(5).own), 1)

    def test_queue_opt_in_and_reserved_population_bound(self):
        ai, w, _ = self.make("""
          (defrule (true) => (set-strategic-number sn-enable-training-queue 1))
          (defrule (can-train villager) => (train villager))
          (defrule (housing-headroom == 0) (population-headroom > 0) =>
              (set-goal 19 1))
        """)
        for i in range(3):
            w.spawn(5, "villager", (6.5+i, 11.5))
        self.assertEqual(len(self.issue(w, ai)), 1)
        w.step()
        self.assertEqual(len(self.issue(w, ai)), 1)
        self.assertEqual(ai.goals[19], 1)
        w.step()
        self.assertFalse(self.issue(w, ai))

    def test_explicit_worker_split_uses_only_discovered_handles_and_returns_cargo(self):
        ai, w, _ = self.make("""
          (defrule (true) => (set-strategic-number sn-wood-gatherer-percentage 100)
             (set-strategic-number sn-food-gatherer-percentage 0))""", stock=(0, 0, 0, 0))
        w.spawn(5, "villager", (10.5, 8.5))
        w.resource("food", (11.5, 8.5), 120)
        site = w.resource("wood", (12.5, 8.5), 150)
        orders = self.issue(w, ai)
        self.assertLess(orders[0].target, 0)
        self.assertEqual(orders[0].target, w.resource_handle(5, site))
        w.advance(until=10)
        self.assertFalse(self.issue(w, ai))
        self.assertEqual(w.observe(5).stock, (0, 0, 0, 0))
        w.advance(until=80)
        self.assertGreater(w.observe(5).stock[1], 0)
        self.assertEqual(w.observe(5).stock[0], 0)

    def test_custom_name_cost_and_empty_script_policy_do_not_inject_other_strategy(self):
        data = Rules.load().export()
        data["types"]["artisan"] = data["types"].pop("villager")
        data["types"]["artisan"]["cost"] = (17, 0, 0, 0)
        ai, w, town = self.make("(defrule (can-train villager) => (train villager))",
                               rules=Rules.from_dict(data), aliases={"villager": "artisan"},
                               stock=(17, 200, 0, 0), auto_gather=False)
        w.spawn(5, "artisan", (10.5, 10.5))
        w.resource("wood", (11, 13), 200)
        self.assertEqual(self.issue(w, ai), (Order(town, "train", item="artisan"),))
        self.assertEqual(w.observe(5).stock, (0, 200, 0, 0))

    def test_civilization_identity_cost_discount_replacement_and_disabled_item(self):
        data = Rules.load().export()
        data["types"]["regional_center"] = deepcopy(data["types"]["town_center"])
        data["civilizations"] = {"regional": {
            "effects": [{"targets": ["villager"], "cost": {"food": .5}}],
            "disabled": ["house"], "replacements": {"town_center": "regional_center"},
        }}
        rules = Rules.from_dict(data)
        layout = Grid.plain(44, 21)
        w = World(layout, [Slot(5, stock=(25, 80, 0, 0), civ="regional", cap=23), Slot(19)], rules=rules)
        home = w.spawn(5, "town_center", (8, 8))
        w.spawn(5, "villager", (10.5, 8.5))
        seat = Seat(5, layout.rows, {5: (8, 8), 19: (39, 8)})
        script = parse("""
          (defrule (civ-selected 42) (not (can-build house)) (population-headroom == 22)
             (can-train 83) => (train 83))
          (defrule (food-amount == 0) (population-headroom == 21) => (set-goal 90 1))
        """)
        ai = Controller(script, seat, rules=rules, civilizations={42: "regional"})
        self.assertEqual(self.issue(w, ai), (Order(home, "train", item="villager"),))
        self.assertEqual(ai.goals, {90: 1})
        self.assertEqual(w.observe(5).stock, (0, 80, 0, 0))
        self.assertEqual(w.observe(5).disabled, ("house",))
        self.assertEqual(w.observe(5).own[0].kind, "regional_center")
        self.assertEqual(rules.types["villager"].cost[0], 50)
        audit(w)

    def test_research_changes_cost_and_opens_second_producer_only_after_completion(self):
        data = Rules.load().export()
        data["types"]["militia"].update(producers=["range"], requires_any=["mill", "lumber_camp", "market"],
                                         min_required=2, bypass_any=["castle"])
        data["techs"]["discount"] = {
            "producer": "town_center", "age": 1, "seconds": 5, "cost": (10, 0, 0, 0),
            "effects": [{"targets": ["militia"], "cost": {"food": .5}}],
        }
        ai, w, home = self.make("""
             (defrule (can-research discount) => (research discount))
             (defrule (can-train militia) => (train militia))
        """, rules=Rules.from_dict(data), stock=(40, 0, 20, 0))
        other = w.spawn(5, "range", (15.5, 8.5))
        w.spawn(5, "mill", (8, 15))
        self.assertEqual(self.issue(w, ai), (Order(home, "research", item="discount"),))
        w.advance(until=6)
        self.assertIn("discount", w.observe(5).techs)
        self.assertFalse(self.issue(w, ai))
        w.spawn(5, "castle", (22, 10))
        w.step()
        self.assertEqual(self.issue(w, ai), (Order(other, "train", item="militia"),))
        self.assertEqual(w.observe(5).stock, (0, 0, 0, 0))

    def test_match_civilizations_and_start_ages_are_seat_specific(self):
        data = Rules.load().export()
        data["civilizations"] = {"regional": {}}
        rules = Rules.from_dict(data)
        cfg = Match(teams=(None, None, None), civs=("", "regional", ""), ages=(1, 3, 1))
        w, _ = setup(cfg, rules=rules)
        p = parse("(defrule (civ-selected regional) (current-age == castle-age) => (set-goal 6 1))")
        ai = for_match(p, cfg, 2, rules=rules)
        ai(w.observe(2))
        self.assertEqual(ai.goals[6], 1)
        with self.assertRaises(ValueError):
            for_match(p, cfg, 2, rules=rules, civ="different")

    def test_configurable_opening_and_per_seat_replacement(self):
        cfg = Match(teams=(9, 9, 7), terrain="coast", rotation=2, cap=55, limit_s=60)
        book = openings()
        book["stock"] = [50, 25, 0, 0]
        original = deepcopy(book)
        w, bots = setup(cfg, book=book, reverse=True, seed=47)
        script = parse("(defrule (can-train villager) => (train villager))")
        bots[3] = for_match(script, cfg, 3, book=book, reverse=True, humans=(1, 2), auto_gather=False)
        home = next(u.pos for u in w.observe(3).own if u.kind == "town_center")
        self.assertEqual(bots[3].seat.home, home)
        self.assertEqual(bots[3].seat.cap, 55)
        res = run(w, bots, interval=3, until=36)
        self.assertEqual(res["players"]["3"]["produced"], {"villager": 1})
        self.assertFalse(res["players"]["3"]["built"])
        self.assertEqual(original, book)
