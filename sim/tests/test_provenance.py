"""The recorded steps explain ``Rules.profile`` exactly, and recording changes nothing."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from itertools import permutations
import json
from pathlib import Path
from random import Random
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

from sim import Grid, Order, Rules, Slot, World, provenance
from sim.native import research_check
from sim.provenance import BLOCKED, CHANGED, UNCHANGED, check, flat, origins, replay, report, shown, trace

ROOT = Path(__file__).resolve().parents[2]
STANDARD = ROOT / "sim" / "standard.json"
FINGERPRINTS = {     # as pinned in test_civ_research_effects
    None: "f78108ffa1e8861df764187050b287775558f6647a0fa1d6cd5e5069215e2fd4",
    STANDARD: "24ddde3f958eca968e93975b2f2f37be3dfd255d7c7562459f721c00cb6d9583"}


def orders(rules, civ, rng, count):
    """Nothing, every single technology, file order, reverse order and random orders."""
    banned = rules.civilizations[civ].disabled if civ else ()
    names = [n for n in rules.techs if n not in banned]
    yield from ((), *((n,) for n in names), tuple(names), tuple(reversed(names)))
    for _ in range(count):
        yield tuple(rng.sample(names, rng.randint(2, len(names))))


def custom(**changes):
    """Bundled standard rules with extra sections merged in."""
    raw = Rules.load(STANDARD).export()
    for section, rows in changes.items():
        for name, row in rows.items():
            raw[section][name] = {**raw[section].get(name, {}), **row}
    return Rules.from_dict(raw)


def chain(steps, field):
    return [(s.turn, s.path[1], s.before, s.after, s.status) for s in steps if s.field == field]


class PublicRulesTest(unittest.TestCase):
    def equal(self, rules, civ, techs):
        found = trace(rules, civ, techs)
        self.assertEqual(repr(found.result), repr(rules.profile(civ, techs)))
        self.assertEqual(check(found, rules), [])
        return found

    def test_every_civilization_and_many_orders_equal_the_profile(self):
        rng, count = Random(126), 0
        for source, pinned in FINGERPRINTS.items():
            rules = Rules.load(source)
            for civ in ("", *rules.civilizations):
                for techs in orders(rules, civ, rng, 25):
                    self.equal(rules, civ, techs)
                    count += 1
            self.assertEqual(rules.fingerprint, pinned)
            self.assertEqual(Rules.from_dict(rules.export()).fingerprint, pinned)
        self.assertGreater(count, 200)

    def test_paired_classes_triggers_and_disabled_lines_equal_the_profile(self):
        rules, rng, seen = research_check.rules(), Random(7), set()
        for civ in ("", *rules.civilizations):
            for techs in orders(rules, civ, rng, 25):
                seen.update((s.table, s.field.split(".")[0], s.status, s.reason, s.path[2])
                            for s in self.equal(rules, civ, techs).steps)
        for table, field in (("types", "hp"), ("types", "attacks"), ("types", "armors"), ("types", "cost"),
                             ("techs", "cost"), ("techs", "seconds"), ("rates", "rate"),
                             ("supplies", "amount"), ("lines", "line"), ("panel", "kind")):
            self.assertIn((table, field, CHANGED), {row[:3] for row in seen})
        self.assertIn((BLOCKED, "disabled"), {row[2:4] for row in seen})
        self.assertLessEqual({"effects", "changes", "on_research", "rates", "supplies", "upgrades",
                              "starting_supplies", "replacements"}, {row[4] for row in seen})

    def test_random_rules_agree_and_fail_alike(self):
        rng, good, bad = Random(59), 0, 0
        for _ in range(25):
            try:
                rules = research_check.random_rules(rng)
            except (ValueError, OverflowError):
                continue
            for civ in ("", *rules.civilizations):
                techs = tuple(rng.sample(sorted(rules.techs), rng.randint(0, 12)))
                if rng.random() < .2:
                    techs += techs[:1]
                try:
                    rules.profile(civ, techs)
                except (ValueError, KeyError) as exc:
                    with self.assertRaises(type(exc)) as caught:
                        trace(rules, civ, techs)
                    self.assertEqual(str(caught.exception), str(exc))
                    bad += 1
                else:
                    self.equal(rules, civ, techs)
                    good += 1
        self.assertGreater(good, 30)
        self.assertGreater(bad, 3)

    def test_history_alone_rebuilds_the_definition_behind_every_name(self):
        rules, rng = research_check.rules(), Random(3)
        for civ in ("", *rules.civilizations):
            for techs in orders(rules, civ, rng, 4):
                found = trace(rules, civ, techs)
                for name, spec in rules.types.items():
                    now = {"kind": name, **flat(spec)}
                    for s in found.history(name):
                        if s.table in ("types", "panel") and s.reason != "no_class":
                            self.assertEqual(now.get(s.field), s.before)
                            now[s.field] = s.after
                    final = found.final(name)
                    self.assertEqual({k: now.get(k) for k in final if k != "amount"},
                                     {k: v for k, v in final.items() if k != "amount"})


class ExplanationTest(unittest.TestCase):
    def setUp(self):
        self.rules = Rules.load(STANDARD)

    def test_one_field_stacks_in_order_and_the_replacement_keeps_its_own_upgrades(self):
        found = trace(self.rules, "maritime", ("fletching", "naval_drill", "bodkin_arrow"))
        self.assertEqual(chain(found.history("galley"), "attack"), [
            (1, "fletching", 6, 7, CHANGED),
            (3, "bodkin_arrow", 7, 8, CHANGED)])
        # The base war galley has attack 7. It is not in fletching's groups, so both show 7 at
        # the switch and only bodkin_arrow raises the successor.
        self.assertEqual(chain(found.history("galley"), "kind"),
                         [(2, "naval_drill", "galley", "war_galley", CHANGED)])
        self.assertEqual(found.final("galley")["kind"], "war_galley")
        speed = found.history("galley", "speed")
        self.assertEqual([(s.path, s.operation, s.before) for s in speed],
                         [(("civilizations", "maritime", "effects", 0), (("multiply", 1.08),), 1.43)])
        costs = trace(self.rules, "cavalry", ("bloodlines",)).history("knight", "cost")
        self.assertEqual([(s.field, s.before, s.after) for s in costs], [("cost.gold", 75, 68)])

    def test_the_order_changes_a_rounded_result_and_the_trace_shows_where(self):
        rules = custom(techs={
            "loom": {"effects": [{"targets": ["villager"], "add": {"hp": 15}}]},
            "bow_saw": {"requires": [], "effects": [{"targets": ["villager"], "multiply": {"hp": 1.1}}]}})
        for techs, expected in ((("loom", "bow_saw"), [(25, 40), (40, 44)]),
                                (("bow_saw", "loom"), [(25, 28), (28, 43)])):
            steps = trace(rules, "", techs).history("villager", "hp")
            self.assertEqual([(s.before, s.after) for s in steps], expected)
            self.assertEqual({dict(s.operation)["round"] for s in steps}, {"half_up"})

    def test_a_chain_of_upgrades_moves_every_name_in_it(self):
        rules = research_check.rules()
        found = trace(rules, "", ("crossbows", "arbalests"))
        self.assertEqual([(s.before, s.after) for s in found.steps
                          if s.target == "archer" and s.field == "kind"],
                         [("archer", "crossbowman"), ("crossbowman", "arbalest")])
        # Second rank first: the archer goes straight to the last rank.
        found = trace(rules, "", ("arbalests", "crossbows"))
        self.assertEqual([s.after for s in found.history("archer", "kind")], ["arbalest"])
        self.assertEqual((found.turns[0].premature, found.turns[1].premature), (("crossbows",), ()))
        self.assertEqual(trace(rules, "", ("arbalests",)).turns[0].absent, ("crossbows",))

    def test_plain_rules_keep_their_own_line_and_repeat_semantics(self):
        raw = Rules.load().export()
        raw["types"]["arbalest"] = dict(raw["types"]["crossbowman"])
        raw["techs"]["arbalests"] = dict(raw["techs"]["crossbows"], convert=["crossbowman", "arbalest"])
        rules = Rules.from_dict(raw)
        self.assertFalse(rules.extended)
        for techs in permutations(("crossbows", "arbalests", "fletching")):
            found = trace(rules, "", techs)
            self.assertEqual(check(found, rules), [])
            self.assertEqual(found.final("archer")["kind"], rules.profile("", techs)[4]["archer"])
        # Without extended rules a repeated technology is applied twice. The trace says so.
        twice = trace(rules, "", ("forging", "forging"))
        self.assertEqual(chain(twice.history("knight"), "attack"),
                         [(1, "forging", 10, 11, CHANGED), (2, "forging", 11, 12, CHANGED)])
        self.assertEqual([t.repeated for t in twice.turns], [False, True])
        self.assertEqual(check(twice, rules), [])

    def test_civilization_replacements_and_blocked_or_repeated_lines(self):
        rules = custom(civilizations={
            "desert": {"replacements": {"scout": "knight"}, "disabled": ["cavalier"]},
            "early": {"replacements": {"archer": "crossbowman"}}})
        found = trace(rules, "desert", ("cavalier_line",))
        self.assertEqual(found.history("scout", "kind")[0].path, ("civilizations", "desert", "replacements"))
        self.assertEqual([(s.target, s.status, s.reason) for s in found.history("scout", "line")],
                         [("scout", CHANGED, ""), ("knight", BLOCKED, "disabled")])
        self.assertEqual(found.turns[0].changed, 0)
        self.assertEqual(check(found, rules), [])
        again = trace(rules, "early", ("crossbows",)).history("archer", "line")
        self.assertEqual([(s.turn, s.status, s.reason) for s in again],
                         [(0, CHANGED, ""), (1, UNCHANGED, "already")])

    def test_a_direct_link_is_not_mistaken_for_a_downgrade(self):
        raw = research_check.rules().export()
        raw["types"]["siege_ram"] = dict(raw["types"]["battering_ram"], hp=300)
        raw["techs"]["siege_rams"] = dict(
            producer="workshop", age=4, seconds=2, cost=[500, 0, 0, 0],
            conversions=[["ram", "siege_ram"], ["battering_ram", "siege_ram"]])
        rules = Rules.from_dict(raw)
        found = trace(rules, "", ("siege_rams", "capped_ram"))
        last = found.history("ram")[-1]
        self.assertEqual((last.table, last.before, last.after, last.status, last.reason, last.resolved),
                         ("lines", "siege_ram", "battering_ram", CHANGED, "direct_only", "siege_ram"))
        self.assertEqual([s.after for s in found.history("ram", "kind")], ["siege_ram"])
        self.assertEqual(found.final("ram")["kind"], "siege_ram")
        self.assertIn("[direct link, ram resolves to siege_ram]", provenance.text(report(found, rules, ("ram",))))
        self.assertEqual(check(found, rules), [])
        ordered = trace(rules, "", ("capped_ram", "siege_rams")).history("ram", "line")
        self.assertEqual([(s.after, s.resolved, s.reason) for s in ordered],
                         [("battering_ram", "battering_ram", ""), ("siege_ram", "siege_ram", "")])

    def test_exact_cancellation_and_rounding_have_different_reasons(self):
        for name, multiply, add, reason in (("exact", 2, -25, "cancelled"), ("decimal", 1.1, -2.5, "cancelled"),
                                            ("down", 1.01, 0, "rounded"), ("up", .99, 0, "rounded"),
                                            ("nearly", 2, -24.9, "rounded")):
            with self.subTest(name=name):
                rules = custom(techs={"loom": {"effects": [
                    {"targets": ["villager"], "multiply": {"hp": multiply}, "add": {"hp": add}}]}})
                step, = trace(rules, "", ("loom",)).history("villager", "hp")
                self.assertEqual((step.before, step.after, step.status, step.reason), (25, 25, UNCHANGED, reason))

    def test_steps_without_effect_are_listed_with_a_reason(self):
        sight = Rules.load(STANDARD).types["villager"].sight
        rules = custom(
            types={"knight": {"attacks": [[11, 5]], "armors": [[4, 2]]}},
            techs={"loom": {"effects": [
                {"targets": ["villager"], "multiply": {"hp": 1.001, "speed": 1}, "cost": {"gold": .5}},
                {"targets": ["villager"], "multiply": {"sight": 2}, "add": {"sight": -sight}}]}},
            civilizations={})
        rows = {s.field: (s.status, s.reason) for s in trace(rules, "", ("loom",)).steps}
        self.assertEqual(rows, {"hp": (UNCHANGED, "rounded"), "speed": (UNCHANGED, "neutral"),
                                "cost.gold": (UNCHANGED, "zero_base"), "sight": (UNCHANGED, "cancelled")})
        # Paired damage never reads the panel, so a panel change without its class has no effect.
        found = trace(rules, "", ("forging", "scale"))
        rows = {s.field: (s.status, s.reason) for s in found.history("knight")}
        self.assertEqual(rows, {
            "attack": (CHANGED, ""), "attacks.4": (UNCHANGED, "no_class"), "armor": (CHANGED, ""),
            "armors.4": (CHANGED, ""), "shield": (CHANGED, ""), "armors.3": (UNCHANGED, "no_class")})
        self.assertEqual(check(found, rules), [])
        # Rules.apply ignores unknown groups. An age without modifiers has no steps.
        rules = custom(techs={"forging": {"groups": ["infantry", "nobody"]}})
        turns = trace(rules, "", ("wheelbarrow", "forging", "feudal")).turns
        self.assertEqual([(t.unmatched, t.premature, t.changed > 0) for t in turns],
                         [((), ("feudal",), True), (("nobody",), ("feudal",), True), ((), (), False)])

    def test_illegal_input_is_refused_like_the_profile(self):
        for rules, civ, techs, error in (
                (self.rules, "nobody", (), ValueError), (self.rules, "", ("nothing",), ValueError),
                (self.rules, "maritime", ("bloodlines",), ValueError),
                (self.rules, "", ("loom", "loom"), ValueError),
                (Rules.load(), "", ("nothing",), KeyError)):
            with self.subTest(civ=civ, techs=techs):
                with self.assertRaises(error) as plain:
                    rules.profile(civ, techs)
                with self.assertRaises(error) as traced:
                    trace(rules, civ, techs)
                self.assertEqual(str(traced.exception), str(plain.exception))
        with self.assertRaises(ValueError):
            trace(self.rules).history("nothing")

    def test_a_cycle_that_a_later_step_opens_is_followed(self):
        rules = custom(techs={
            "one": {"producer": "stable", "age": 1, "seconds": 1, "convert": ["knight", "cavalier"]},
            "two": {"producer": "stable", "age": 1, "seconds": 1, "convert": ["cavalier", "knight"]},
            "three": {"producer": "stable", "age": 1, "seconds": 1, "convert": ["knight", "scout"]}})
        found = trace(rules, "", ("one", "two", "three"))
        self.assertEqual(found.final("cavalier")["kind"], "scout")
        self.assertEqual(check(found, rules), [])
        with self.assertRaisesRegex(ValueError, "cyclic"):
            trace(rules, "", ("one", "two"))
        self.assertEqual([s.resolved for s in found.steps if s.table == "lines"], ["cavalier", None, "scout"])
        self.assertIn("resolves to nothing yet: cycle", provenance.text(report(found, rules)))


class DifferenceTest(unittest.TestCase):
    """Deliberate errors. A check that cannot fail proves nothing."""
    def setUp(self):
        self.rules = research_check.rules()
        self.found = trace(self.rules, "triggered", ("forging", "crossbows", "horse_collar"))
        self.assertEqual(check(self.found, self.rules), [])

    def test_every_removed_or_altered_change_is_reported(self):
        steps = self.found.steps
        for i, step in enumerate(steps):
            if step.status != CHANGED:
                continue
            with self.subTest(step=step):
                self.assertTrue(replay(replace(self.found, steps=steps[:i] + steps[i + 1:]), self.rules))
                wrong = replace(step, after=step.after + 1 if type(step.after) in (int, float) else "?")
                self.assertTrue(replay(replace(self.found, steps=(*steps[:i], wrong, *steps[i + 1:])),
                                       self.rules))

    def test_wrong_order_rules_or_number_type_are_reported(self):
        steps = self.found.steps
        self.assertTrue(replay(replace(self.found, steps=steps[::-1]), self.rules))
        for ask in (check, replay, origins):
            self.assertEqual([row["where"] for row in ask(self.found, Rules.load(STANDARD))], ["rules"])
        i = next(i for i, s in enumerate(steps) if s.field == "hp" and s.status == CHANGED)
        wrong = replace(steps[i], after=float(steps[i].after))
        self.assertTrue(replay(replace(self.found, steps=(*steps[:i], wrong, *steps[i + 1:])), self.rules))

    def test_a_backend_that_disagrees_is_named(self):
        types, *rest = self.found.result
        types = {**types, "knight": replace(types["knight"], hp=types["knight"].hp + 1)}
        kernel = SimpleNamespace(profile=lambda *args: (types, *rest))
        with mock.patch("sim.rules.research_kernel", lambda: kernel):
            row = dict(where="types.knight.hp", steps=types["knight"].hp - 1, expected=types["knight"].hp)
            self.assertEqual(check(self.found, self.rules),
                             [dict(part=part, **row) for part in ("values", "shown")])
            # The trace itself never asks the kernel.
            self.assertEqual(trace(self.rules, "triggered", self.found.researched), self.found)


class OriginTest(unittest.TestCase):
    """Two independent steps: any order gives the same values, so only the sources can tell."""
    def setUp(self):
        self.rules = Rules.load(STANDARD)
        self.found = trace(self.rules, "", ("double_bit_axe", "gold_mining"))
        self.assertEqual([(s.order, s.turn, s.path, s.target) for s in self.found.steps],
                         [(1, 1, ("techs", "double_bit_axe", "rates"), "wood"),
                          (2, 2, ("techs", "gold_mining", "rates"), "gold")])
        self.assertEqual(check(self.found, self.rules), [])

    def refused(self, where=None, **changes):
        """The values still replay, and exactly the sources are wrong."""
        wrong = replace(self.found, **changes)
        self.assertEqual(replay(wrong, self.rules), [])
        found = check(wrong, self.rules)
        self.assertEqual({row["part"] for row in found}, {"sources"})
        self.assertEqual(found, origins(wrong, self.rules))
        if where is not None:
            self.assertEqual([row["where"] for row in found], where)
        state = report(wrong, self.rules)["check"]
        self.assertEqual([state[k] for k in ("equal", "values", "shown", "sources")],
                         [False, True, True, False])
        json.dumps(state, allow_nan=False)

    def test_swapped_steps_are_refused_even_when_renumbered(self):
        a, b = self.found.steps
        self.refused(steps=(b, a))
        self.refused(steps=(replace(b, order=1), replace(a, order=2)))
        self.refused(steps=(replace(b, order=1, turn=1), replace(a, order=2, turn=2)))

    def test_every_altered_source_field_is_named(self):
        a, b = self.found.steps
        for field, values in dict(
                order=(0, 1, 3, 2.0), turn=(0, 1, 3), status=(UNCHANGED, BLOCKED), reason=("neutral",),
                path=(a.path, ("techs", "gold_mining", "effects", 0), ("civilizations", "x", "rates")),
                operation=((), (("multiply", 9),), (("add", 1.15),))).items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.refused([f"step #2 {field}"], steps=(a, replace(b, **{field: value})))

    def test_missing_altered_and_invented_turns_are_refused(self):
        a, b = self.found.turns
        self.refused(["turns", "turn #1 turn", "turn #1 tech"], turns=(b,))
        self.refused(["turns", "turn #2"], turns=(a,))
        self.refused(["turns", "turn #3"], turns=(a, b, replace(b, turn=3)))
        self.refused(turns=(b, a))
        for field, value in dict(turn=7, tech="loom", repeated=True, changed=0, unmatched=("x",),
                                 premature=("x",), absent=("x",)).items():
            self.refused([f"turn #2 {field}"], turns=(a, replace(b, **{field: value})))

    def test_steps_that_change_nothing_cannot_be_invented_or_dropped(self):
        a, b = self.found.steps
        idle = replace(b, order=3, before=b.after, operation=(("multiply", 1),), status=UNCHANGED,
                       reason="neutral")
        self.refused(["steps", "step #3"], steps=(a, b, idle))
        rules = custom(techs={"loom": {"effects": [
            {"targets": ["villager"], "multiply": {"speed": 1}, "add": {"hp": 5}}]}})
        found = trace(rules, "", ("loom",))
        kept = tuple(s for s in found.steps if s.status == CHANGED)
        self.assertLess(len(kept), len(found.steps))
        for steps in (kept, tuple(replace(s, order=i) for i, s in enumerate(kept, 1))):
            wrong = replace(found, steps=steps)
            self.assertEqual(replay(wrong, rules), [])
            self.assertEqual({row["part"] for row in check(wrong, rules)}, {"sources"})

    def test_a_dropped_effective_step_breaks_both_parts(self):
        wrong = replace(self.found, steps=self.found.steps[:1])
        self.assertEqual({row["part"] for row in check(wrong, self.rules)}, {"sources", "values"})

    def test_the_input_and_label_belong_to_the_source(self):
        self.assertTrue(check(replace(self.found, researched=("gold_mining", "double_bit_axe")), self.rules))
        for changes in (dict(civ="nobody"), dict(researched=("nothing",)), dict(researched=("loom",) * 2)):
            self.assertEqual([row["where"] for row in check(replace(self.found, **changes), self.rules)],
                             ["input"])

    def test_parts_that_did_not_run_are_not_reported_as_equal(self):
        for changes, where in ((dict(label="another label"), "rules"), (dict(fingerprint="0" * 64), "rules"),
                               (dict(researched=("nothing",)), "input"), (dict(civ="nobody"), "input")):
            with self.subTest(changes=changes):
                wrong = replace(self.found, **changes)
                with mock.patch.object(Rules, "profile", autospec=True, side_effect=Rules.profile) as profile:
                    document = report(wrong, self.rules, ("wood",))
                    self.assertEqual(check(wrong, self.rules), document["check"]["differences"])
                profile.assert_not_called()
                state = json.loads(json.dumps(document))["check"]
                self.assertEqual([row["where"] for row in state.pop("differences")], [where])
                self.assertEqual(state, dict(equal=False, values=None, shown=None, sources=False))
                out = provenance.text(document)
                self.assertIn("\nvalues against Rules.profile: not checked\n"
                              "shown result against Rules.profile: not checked\n"
                              "sources against a new trace: DIFFERENT\n", out)

    def test_names_inside_definitions_are_compared(self):
        types, techs, *rest = self.found.result
        for result, where in (
                (({**types, "knight": replace(types["knight"], name="archer")}, techs, *rest),
                 "types.knight.name"),
                ((types, {**techs, "loom": replace(techs["loom"], name="scale")}, *rest), "techs.loom.name")):
            with self.subTest(where=where):
                row = dict(where=where, steps=where.split(".")[1], expected=result[0]["knight"].name
                           if where.startswith("types") else "scale")
                both = [dict(part=part, **row) for part in ("values", "shown")]
                self.assertEqual(check(self.found, self.rules, result), both)
                kernel = SimpleNamespace(profile=lambda *args, result=result: result)
                with mock.patch("sim.rules.research_kernel", lambda: kernel):
                    self.assertEqual(check(self.found, self.rules), both)
                swapped = dict(part="shown", where=where, steps=row["expected"], expected=row["steps"])
                self.assertEqual(check(replace(self.found, result=result), self.rules), [swapped])


class ShownTest(unittest.TestCase):
    """The stored result is what gets displayed. Its dictionaries can still be written to."""
    def test_a_changed_result_is_never_reported_as_equal(self):
        rules = research_check.rules()

        def alias(result):
            result[4]["archer"] = "crossbowman"

        def hp(result):
            result[0]["arbalest"] = replace(result[0]["arbalest"], hp=1)

        def rate(result):
            result[2]["wood"] *= 2

        def supply(result):
            result[3]["farm"] = "food", 1

        def price(result):
            result[1]["loom"] = replace(result[1]["loom"], cost=(0, 0, 1, 0))

        def missing(result):
            del result[0]["knight"]

        for change, target, field, where in (
                (alias, "archer", "kind", "aliases"), (hp, "archer", "hp", "types.arbalest.hp"),
                (rate, "wood", "rate", "rates.wood.rate"), (supply, "farm", "amount", "supplies.farm.amount"),
                (price, "loom", "cost", "techs.loom.cost.gold"), (missing, "archer", "hp", "definitions")):
            with self.subTest(change=change.__name__):
                found = trace(rules, "", ("double_bit_axe", "crossbows", "arbalests"))
                self.assertEqual(check(found, rules), [])
                before = found.final(target)
                change(found.result)
                self.assertEqual((replay(found, rules), origins(found, rules)), ([], []))
                self.assertEqual([(row["part"], row["where"]) for row in check(found, rules)],
                                 [("shown", where)])
                document = report(found, rules, (target,), (field,))
                if change is not missing:
                    self.assertNotEqual(found.final(target), before)
                self.assertEqual({k: v for k, v in document["check"].items() if k != "differences"},
                                 dict(equal=False, values=True, shown=False, sources=True))
                self.assertIn("shown result against Rules.profile: DIFFERENT", provenance.text(document))
                self.assertEqual(shown(trace(rules, "", found.researched), rules), [])

    def test_disabled_items_are_displayed_and_compared(self):
        rules = Rules.load(STANDARD)
        found = trace(rules, "maritime")
        wrong = replace(found, result=(*found.result[:5], frozenset()))
        self.assertEqual([(row["part"], row["where"]) for row in check(wrong, rules)], [("shown", "disabled")])


class CompatibilityTest(unittest.TestCase):
    def test_a_subclass_with_the_original_apply_signature_still_works(self):
        class Plain(Rules):
            def apply(self, types, tech):
                calls.append(tech.name)
                return super().apply(types, tech)

        for source, civ in ((None, ""), (STANDARD, ""), (STANDARD, "cavalry")):
            with self.subTest(source=source, civ=civ):
                calls = []
                rules, normal = Plain.load(source), Rules.load(source)
                techs = "forging", "scale"
                self.assertEqual(rules.profile(civ, techs), normal.profile(civ, techs))
                self.assertEqual(calls[-2:], ["forging", "scale"])
                found = trace(rules, civ, ("forging", "scale"))
                self.assertEqual(found, trace(normal, civ, ("forging", "scale")))
                self.assertEqual(check(found, rules), [])

    def test_calls_without_a_trace_keep_their_original_arguments(self):
        from sim import civilizations
        rules = Rules.load(STANDARD)
        with mock.patch.object(Rules, "apply", autospec=True, side_effect=Rules.apply) as flat_step, \
                mock.patch.object(civilizations, "apply", side_effect=civilizations.apply) as effects:
            rules.profile("cavalry", ("forging", "bloodlines"))
        self.assertEqual([(len(c.args), c.kwargs) for c in flat_step.call_args_list], [(3, {})] * 2)
        self.assertEqual([(len(c.args), c.kwargs) for c in effects.call_args_list], [(3, {})] * 3)


class IsolationTest(unittest.TestCase):
    def world(self):
        w = World(Grid.plain(36, 28), [Slot(1, civ="cavalry", age=3, stock=(900,) * 4), Slot(2)],
                  rules=Rules.load(STANDARD), hz=2, trace=True)
        w.spawn(1, "knight", (12.5, 12.5), hp=9)
        stable = w.spawn(1, "stable", (8.5, 8.5))
        w.issue({1: [Order(stable, "research", item="bloodlines")]})
        return w

    def test_reading_a_match_changes_neither_it_nor_its_fork(self):
        left, right = self.world(), self.world()
        branch = left.fork()
        for _ in range(110):
            for w in (left, branch):
                p = w.players[1]
                found = trace(w.rules, p.slot.civ, p.techs)
                self.assertEqual(found.result[0], p.types)
                w.step()
            right.step()
        self.assertEqual(left.players[1].techs, ["bloodlines"])
        self.assertEqual({w.checksum() for w in (left, branch, right)}, {right.checksum()})
        self.assertEqual(left.events, right.events)
        self.assertEqual(left.rules.fingerprint, FINGERPRINTS[STANDARD])

    def test_normal_runs_never_observe_or_import_the_module(self):
        with mock.patch("sim.rules.Rules.resolve", autospec=True, side_effect=Rules.resolve) as called:
            self.world().advance(until=55)
        self.assertTrue(called.call_args_list)
        self.assertTrue(all(len(c.args) == 3 and not c.kwargs for c in called.call_args_list))
        code = ("import sys, sim, sim.__main__, sim.match, sim.session; "
                "sys.exit('sim.provenance' in sys.modules)")
        done = subprocess.run([sys.executable, "-E", "-S", "-B", "-c", code], cwd=ROOT, capture_output=True)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))


class CommandTest(unittest.TestCase):
    def call(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = provenance.main(args)
        return code, out.getvalue(), err.getvalue()

    def test_json_selects_targets_and_fields_and_lists_what_is_left_out(self):
        base = ("--rules", str(STANDARD), "--civ", "cavalry", "--tech", "bloodlines,cavalier_line")
        code, out, err = self.call(*base, "--target", "knight", "--field", "hp", "--json")
        self.assertEqual((code, err), (0, ""))
        document = json.loads(out)
        self.assertEqual([(s["table"], s["before"], s["after"]) for s in document["steps"]],
                         [("types", 100, 120), ("panel", 120, 140)])
        self.assertEqual(document["final"], {"knight": {"kind": "cavalier", "hp": 140}})
        self.assertEqual(document["check"],
                         {"equal": True, "values": True, "shown": True, "sources": True, "differences": []})
        self.assertIn("sim/auras.py", [row["where"] for row in document["excluded"]])
        for target in ("masonry", "wood", "farm", "bloodlines"):
            code, out, _ = self.call(*base, "--target", target, "--json")
            self.assertEqual((code, list(json.loads(out)["final"])), (0, [target]))

    def test_text_errors_and_a_difference_have_distinct_results(self):
        code, out, _ = self.call("--tech", "forging,forging", "--target", "knight", "--field", "attack")
        self.assertEqual(code, 0)
        self.assertIn("types.knight.attack: 11 -> 12", out)
        self.assertIn("repeated", out)
        for args in (("--tech", "nothing"), ("--civ", "nobody"), ("--target", "nobody"),
                     ("--rules", "missing.json")):
            code, out, err = self.call(*args)
            self.assertEqual((code, out), (2, ""))
            self.assertTrue(err)
        with mock.patch.object(provenance, "check", lambda *a: [
                dict(part="values", where="x", steps=1, expected=2)]):
            code, out, _ = self.call()
        self.assertEqual(code, 1)
        self.assertIn("DIFFERENT", out)

    def test_a_requested_zero_an_absent_field_and_a_typing_error_all_look_different(self):
        base = ("--rules", str(STANDARD), "--target", "knight")
        fields = ("--field", "cost.wood", "--field", "requires", "--field", "attacks.4", "--field", "rate")
        code, out, _ = self.call(*base, *fields)
        self.assertEqual(code, 0)
        self.assertIn("final knight: kind=knight cost.wood=0 requires=() attacks.4=(absent) rate=(absent)\n",
                      out)
        document = json.loads(self.call(*base, *fields, "--json")[1])
        self.assertEqual(document["final"], {"knight": {"kind": "knight", "cost.wood": 0, "requires": []}})
        self.assertEqual(document["absent"], {"knight": ["attacks.4", "rate"]})
        self.assertIn("without zero and empty fields", self.call(*base)[1])
        found = trace(Rules.load(STANDARD))
        for field in ("cost.wod", "cots", "cost.", "attacks.x", "hp.1", "name", ""):
            with self.subTest(field=field):
                for extra in ((), ("--json",)):
                    code, out, err = self.call(*base, "--field", field, *extra)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn("unknown field", err)
                self.assertEqual(self.call("--field", field)[0], 2)
                if field:
                    with self.assertRaisesRegex(ValueError, "unknown field"):
                        found.history("knight", field)

    def test_a_report_can_hide_steps_without_effect(self):
        rules = custom(techs={"loom": {"effects": [{"targets": ["villager"], "add": {"hp": 5},
                                                    "multiply": {"speed": 1}}]}})
        found = trace(rules, "", ("loom",))
        self.assertEqual([len(report(found, rules, changed_only=flag)["steps"]) for flag in (False, True)],
                         [2, 1])


if __name__ == "__main__":
    unittest.main()
