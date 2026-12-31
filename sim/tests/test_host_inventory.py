"""Local negative lookups do not add actors, capabilities or enemy intelligence."""
from copy import deepcopy
from dataclasses import replace
from unittest import TestCase

from sim import Grid, Rules, Slot, World
from sim.per import Seat
from sim.per.host_catalog import Catalog
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


def index():
    def civ(*ids):
        return {"visible_units": list(ids), "entries": [{"kind": "unit", "id": i} for i in ids]}

    return {
        "schema": "sim.catalog.index.v1", "types": {}, "techs": {},
        "lines": {"-249": [{"id": 1132}, {"id": 1134}]},
        "units": {str(i): {"age": age, "available_in_rules": i == 83, "other_form_of": base}
                  for i, age, base in ((83, 1, None), (1808, 1, None), (1132, 3, None),
                                       (1134, 4, None), (42, 4, 331), (331, 4, None))},
        "inventory_classes": {"83": 4, "1808": 3, "1132": 12, "1134": 12, "42": 54, "331": 51},
        "civilizations": {"britons": civ(83, 331), "armenians": civ(83, 1808, 331),
                          "burmese": civ(83, 1132, 1134, 331)},
    }


class InventoryTests(TestCase):
    def setUp(self):
        g = Grid.plain(37, 30)
        rules = Rules.from_dict({"schema": "sim.rules.v1", "label": "lookup", "extends": "reference",
                                 "civilizations": {k: {"label": k} for k in
                                                   ("britons", "armenians", "burmese")}})
        self.w = w = World(g, [Slot(1), Slot(2)], rules=rules)
        w.spawn(1, "town_center", (6, 6))
        w.spawn(2, "town_center", (26, 20))
        self.seat = Seat(1, g.rows, {1: (6, 6), 2: (26, 20)})
        w.spawn(2, "villager", (11.5, 6.5))
        self.assertTrue(w.observe(1).visible)
        self.view = replace(w.observe(1), civ="britons")
        self.cat = Catalog(w.rules, index())

    def run_ai(self, actions, *, catalog=None, loose=False, **changes):
        ai = HostController(script(f"(defrule (true) => {actions})"), self.seat,
                            catalog=catalog or self.cat, allow_approximate=loose)
        self.assertEqual(ai(replace(self.view, **changes)), ())
        return ai

    def test_true_zeros_preserve_local_units_and_queued_counts(self):
        ai = self.run_ai("""(up-find-local c: 1808 c: 10) (up-get-search-state 41)
                            (up-get-fact 26 -249 71) (up-get-fact 26 954 72)
                            (up-get-fact 26 903 73) (up-get-fact 26 109 74)""")
        self.assertEqual([ai.goals[i] for i in (41, 71, 72, 73, 74)], [0, 0, 0, 1, 1])
        for key in ("off-tree/1808", "off-tree/-249", "before-age/954"):
            self.assertEqual(ai.state.counters["inventory/"+key], 1)
        self.assertFalse(ai.state.approximations)
        self.assertEqual(deepcopy(self.cat).digest, self.cat.digest)

    def test_fails_closed_for_available_omitted_or_unknown_units(self):
        for code, kwargs in ((1808, {"civ": "armenians"}), (1808, {"allies": (1, 2)}),
                             (1808, {"civ": ""}), (-249, {"civ": "burmese", "age": 3}),
                             (954, {"age": 4}), (42, {"age": 4}), (777777, {})):
            with self.subTest(code=code, **kwargs):
                with self.assertRaisesRegex(ScriptError, f"unavailable:object:{code}"):
                    self.run_ai(f"(up-get-fact 26 {code} 71)", **kwargs)
        ai = self.run_ai("(up-get-fact 26 -249 71)", civ="burmese", age=2)
        self.assertEqual(ai.state.counters["inventory/before-age/-249"], 1)
        ai = self.run_ai("(up-get-fact 26 -249 71)", civ="burmese", age=3, loose=True)
        self.assertIn("unavailable:object:-249", ai.state.approximations)
        self.assertEqual(ai.state.counters["inventory/unmodeled/-249"], 1)

    def test_no_enemy_or_production_shortcut(self):
        with self.assertRaisesRegex(ScriptError, "unavailable:object:1808"):
            self.run_ai("(up-get-player-fact 2 26 1808 71)")
        with self.assertRaises(ScriptError):
            self.run_ai("(train 1132)")
        with self.assertRaisesRegex(ScriptError, "unavailable:object:1808"):
            self.run_ai("(up-find-local c: 1808 c: 10)", catalog=Catalog(self.w.rules))
        self.assertFalse(self.cat.object_ids(1808))

    def test_off_tree_training_is_diagnosed_without_reserving_the_next_order(self):
        request = "(train 1132)"
        for changes, reason in (
                ({}, "unit_off_tree"), ({"civ": "burmese", "age": 3}, "unknown_profile_item"),
                ({"civ": ""}, "unknown_profile_item"), ({"allies": (1, 2)}, "unknown_profile_item"),
                ({"catalog": Catalog(self.w.rules)}, "unknown_profile_item")):
            with self.subTest(reason=reason, options=list(changes)):
                ai = self.run_ai(request, loose=True, **changes)
                self.assertIn(("train", "1132", reason), ai.blocked)
                self.assertIn("unavailable:object:1132", ai.approximation_counts)
        with self.assertRaisesRegex(ScriptError, "unavailable:object:1132"):
            self.run_ai(request)
        body = """(defrule (true) => (train 1132))
                  (defrule (can-train villager) => (train villager))"""
        ai = HostController(script(body), self.seat, catalog=self.cat, allow_approximate=True)
        order, = ai(replace(self.view, stock=(50, 0, 0, 0), limit=5))
        self.assertEqual((order.verb, order.item), ("train", "villager"))
        self.assertEqual(ai.blocked, (("train", "1132", "unit_off_tree"),))

    def test_rejects_bad_tables_and_distinguishes_digests(self):
        plain = index()
        del plain["inventory_classes"]
        self.assertNotEqual(self.cat.digest, Catalog(self.w.rules, plain).digest)
        for mutation in (lambda v: v["inventory_classes"].pop("42"),
                         lambda v: v["inventory_classes"].update({"42": True}),
                         lambda v: v["units"]["42"].update(age=0),
                         lambda v: v["units"]["42"].update(other_form_of=77777),
                         lambda v: v["lines"].update({"-1": [{"id": 42}]}),
                         lambda v: v["civilizations"]["britons"]["visible_units"].pop()):
            v = index()
            mutation(v)
            with self.assertRaises(ScriptError):
                Catalog(self.w.rules, v)

    def test_two_parent_forms_and_research_gates_are_not_enablers(self):
        data = index()
        data.update(inventory_children={"1252": [1132, 1134]},
                    inventory_research={"19": 2},
                    research={"19": {"required": [101], "required_count": 1, "seconds": 1,
                                    "producer_id": 84, "key": None}})
        catalog = Catalog(self.w.rules, data)
        ai = self.run_ai("(up-find-local c: 1252 c: 240)", catalog=catalog)
        self.assertEqual(ai.state.counters["inventory/off-tree/1252"], 1)
        with self.assertRaisesRegex(ScriptError, "unavailable:object:1252"):
            self.run_ai("(up-find-local c: 1252 c: 240)", catalog=catalog, civ="burmese", age=3)
        for fact in ("research-completed 19", "research-available 19", "can-research 19"):
            ai = HostController(script(f"(defrule ({fact}) => (set-goal 11 1))"), self.seat, catalog=catalog)
            self.assertFalse(ai(self.view))
            self.assertEqual(ai.state.counters["inventory/research-before-age/19"], 1)
            self.assertFalse(ai.goals.get(11))
            with self.assertRaisesRegex(ScriptError, "unavailable:tech:19"):
                ai(replace(self.view, tick=2, age=2))
        for changes in ({"inventory_children": {"1252": [1132, 999999]}},
                        {"inventory_children": {"83": [1132]}},
                        {"inventory_research": {"19": 3}},
                        {"inventory_resources": {"48": {"class_id": 10, "category": 70, "speed100": 80}}}):
            with self.assertRaises(ScriptError):
                Catalog(self.w.rules, data | changes)

    def test_herd_data_and_destination_are_distinct_from_noncombat_resources(self):
        data = index()
        animal = dict(class_id=58, category=70, speed100=70, reach100=0, blast_radius100=0, blast_level=0)
        data["inventory_resources"] = {
            "594": animal, "48": dict(animal, class_id=10, speed100=80),
            "65": dict(animal, class_id=9, speed100=74),
            "349": dict(class_id=15, category=10, speed100=0)}
        # Use a real harvest scene. Never infer a noncombatant's blast
        # level from the appearance of an adjacent animal.
        w = World(Grid.plain(37, 30), [Slot(1), Slot(2)], rules=self.w.rules, systems={
            "harvest": {}, "livestock": {"capture_radius": 3, "speed": .7}})
        w.spawn(1, "town_center", (6, 6))
        w.spawn(2, "town_center", (26, 20))
        w.resource("food", (8.5, 6.5), 100, source="herd")
        w.resource("wood", (9.5, 9.5), 100)
        w.step()
        cat = Catalog(w.rules, data)
        ai = HostController(script("""(defrule (true) =>
            (up-find-local c: 594 c: 1) (up-set-target-object 1 c: 0)
            (up-get-object-data 3 40) (up-get-object-data 12 41)
            (up-get-object-data 13 42) (up-get-object-data 59 43)
            (set-goal 61 12) (set-goal 62 8) (up-target-point 61 action-move -1 -1)
            (disable-self))
            (defrule (game-time >= 1) => (up-get-object-data 52 44) (up-get-object-data 53 45))"""),
                            self.seat, catalog=cat)
        orders = ai(w.observe(1))
        self.assertEqual([ai.goals[i] for i in range(40, 44)], [70, 0, 70, 0])
        w.step({1: orders})
        w.advance(until=w.hz)
        ai(w.observe(1))
        self.assertEqual([ai.goals[i] for i in (44, 45)], [1200, 800])
        bad = HostController(script("""(defrule (true) =>
            (set-strategic-number sn-focus-player-number 0) (up-find-remote c: 915 c: 1) (up-set-target-object 2 c: 0)
            (up-get-object-data 59 41))"""), self.seat, catalog=cat)
        with self.assertRaisesRegex(ScriptError, "node:field:59"):
            bad(w.observe(1))

    def test_own_deposits_are_not_relics_in_transit(self):
        empty = self.run_ai("(up-get-fact 34 amount-relics 31)")
        self.assertEqual(empty.goals[31], 0)
        w = World(Grid.plain(37, 30), [Slot(1), Slot(2)], rules=self.w.rules,
                  systems={"objectives": {}})
        w.spawn(1, "town_center", (6, 6))
        w.spawn(2, "town_center", (26, 20))
        v = w.observe(1)
        pending = replace(v.objectives, own_stored=((42, (1, 2)), (43, (4,))), own_carried=((51, 3),))
        ai = HostController(script("(defrule (true) => (up-get-fact 34 7 31))"),
                            self.seat, catalog=self.cat, allow_approximate=True)
        ai(replace(v, objectives=pending))
        self.assertEqual(ai.goals[31], 3)
        self.assertIn("resource:relic-in-transit", ai.state.approximations)

    def test_partial_or_alias_lines_cannot_disappear(self):
        v = index()
        v["lines"].update({"-247": [{"id": 42}, {"id": 999999}], "-248": [{"id": 42}, {"id": 83}]})
        v["units"]["1808"]["key"] = "town_center"
        roster = Catalog(self.w.rules, v).inventory
        for code in (-247, -248, 1808, 903):
            self.assertIsNone(roster.classify(code, self.view))
