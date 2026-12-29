"""Original programs only. One unittest method may check several tick boundaries."""
from dataclasses import FrozenInstanceError, asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import unittest

from sim.story import (Binding, Budget, ConditionSpec as C, EffectSpec as E, Receipt,
                       StoryError, StoryRuntime, StorySpec, Target, TriggerSpec, load_program)

ROOT = Path(__file__).resolve().parents[1]
COUNTER = ROOT / "tests/fixtures/story_runtime/counter.json"
TARGET = Target("unit.blue", "area.center", 1)
ALWAYS = C("always")
INC = E("add", ("x", 1))
LOW, HIGH = -(1 << 63), (1 << 63) - 1


def trigger(name, *effects, condition=ALWAYS, order=0, display=0, **kwargs):
    return TriggerSpec(name, order, display, condition, effects, **kwargs)


def runtime(*triggers, variables=(("x", 0),), budget=Budget(), program=None):
    spec = program if program is not None else StorySpec(variables, triggers)
    binding = Binding(sha256(b"original standalone fixture").hexdigest(), spec.program_digest,
                      None, "fixture.v1", "fixture.context.v1")
    return StoryRuntime(spec, binding, budget)


def run(engine, stop, state=None, facts=None):
    state = engine.initial() if state is None else state
    results = []
    for tick in range(state.tick + 1, stop + 1):
        result = engine.step(state, tick, facts)
        state = result.state
        results.append(result)
    return results


class FakeFacts:
    def __init__(self, present):
        self.present = present

    def in_area(self, tick, target):
        return self.present if target == TARGET else False


class Scheduling(unittest.TestCase):
    def test_counter_timeline_and_reordered_display(self):
        spec = load_program(COUNTER.read_bytes())
        # Independently expand defaults and encode the source JSON.
        source = json.loads(COUNTER.read_bytes())
        source["triggers"] = [dict({"enabled": True, "cooldown": 0, "max_fires": 1}, **t)
                              for t in source["triggers"]]
        raw = json.dumps(source, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(spec.program_digest, sha256(raw).hexdigest())
        self.assertEqual([t.id for t in spec.triggers], ["finish", "pulse", "boot"])
        reordered = replace(spec, triggers=tuple(replace(t, display_order=t.execution_order)
                                                 for t in spec.triggers))
        self.assertNotEqual(spec.program_digest, reordered.program_digest)
        for program in (spec, reordered):
            results = run(runtime(program=program), 14)
            self.assertEqual({r.state.tick: r.fired for r in results if r.fired},
                             {0: ("boot",), 4: ("pulse",), 7: ("pulse",), 10: ("pulse", "finish")})
            self.assertEqual([dict(r.state.variables)["score"] for r in results],
                             [1] * 4 + [11] * 3 + [21] * 3 + [34] * 5)
            self.assertEqual([r.state.triggers[1].elapsed for r in results[:5]], [0, 0, 0, 1, 0])
            self.assertEqual(results[-1].state.triggers[1].count, 3)

    def test_init_and_sequential_ticks(self):
        engine = runtime(trigger("boot", INC, condition=C("init"), max_fires=5),
                         trigger("zero", INC, condition=C("timer", (0,))))
        first = engine.step(engine.initial(), 0)
        self.assertEqual(first.fired, ("boot", "zero"))
        self.assertEqual(engine.step(first.state, 1).fired, ())
        for state, tick in ((engine.initial(), 1), (first.state, 0), (first.state, 2),
                            (first.state, True), (first.state, 1.0), (first.state, HIGH + 1)):
            with self.subTest(tick=tick), self.assertRaises(StoryError):
                engine.step(state, tick)

    def test_same_order_by_id_chain_and_immediate_close(self):
        engine = runtime(
            trigger("z", INC),
            trigger("c", INC, enabled=False),
            trigger("b", E("activate", ("c", 0, "restart")), enabled=False),
            trigger("a", E("activate", ("b", 0, "restart")), E("deactivate", ("z",))),
        )
        results = run(engine, 3)
        self.assertEqual([r.fired for r in results], [("a",), ("b",), ("c",), ()])
        self.assertEqual(results[-1].state.variables, (("x", 1),))

    def test_close_open_order_and_duplicate_activation(self):
        off = E("deactivate", ("target",))
        on = E("activate", ("target", 0, "restart"))
        later = E("activate", ("target", 3, "restart"))
        for actions, expected in (
            ((on,), [0]), ((on, off), []), ((off, on), [1]), ((off, later, on), [3]),
            ((off, later, off), []), ((off, on, later), [1]),
        ):
            with self.subTest(actions=actions):
                engine = runtime(trigger("first", *actions), trigger("target", INC))
                self.assertEqual([r.state.tick for r in run(engine, 4) if "target" in r.fired],
                                 expected)

    def test_later_control_does_not_undo_a_fire_or_reenter_earlier_trigger(self):
        engine = runtime(trigger("a", INC, max_fires=3),
                         trigger("b", E("deactivate", ("a",)), E("activate", ("a", 2, "resume")),
                                 E("add", ("x", "x"))))
        results = run(engine, 3)
        self.assertEqual([r.fired for r in results], [("a", "b"), (), ("a",), ("a",)])
        self.assertEqual([dict(r.state.variables)["x"] for r in results], [2, 2, 3, 4])

    def test_restart_and_resume_after_pause(self):
        for mode, due in (("resume", 6), ("restart", 8)):
            with self.subTest(mode=mode):
                engine = runtime(
                    trigger("pause", E("deactivate", ("timer",)), condition=C("timer", (2,))),
                    trigger("resume", E("activate", ("timer", 1, mode)), condition=C("timer", (3,))),
                    trigger("timer", INC, condition=C("timer", (4,))),
                )
                results = run(engine, 8)
                self.assertEqual(results[2].state.triggers[2].elapsed, 2)
                self.assertEqual([r.state.tick for r in results if "timer" in r.fired], [due])
                for i in (2, 3, due - 1, due):
                    state = engine.restore(engine.save(results[i].state))
                    self.assertEqual(run(engine, 8, state), results[i + 1:])

    def test_exhaustion_and_self_activation_do_not_reset_count_or_cooldown(self):
        activate = E("activate", ("again", 0, "restart"))
        engine = runtime(trigger("again", INC, E("deactivate", ("again",)), activate,
                                 max_fires=3, cooldown=2),
                         trigger("repeat", activate, max_fires=8))
        results = run(engine, 8)
        self.assertEqual([r.state.tick for r in results if "again" in r.fired], [0, 2, 4])
        self.assertEqual(results[-1].state.triggers[0].count, 3)
        self.assertIsNone(results[-1].state.triggers[0].starts_at)

    def test_boolean_short_circuit_and_committed_variables(self):
        read_world = C("in_area", (TARGET,))
        condition = C("and", (C("or", (C("compare", ("x", "==", "y")), read_world)),
                              C("not", (C("and", (C("compare", ("x", "<", 0)), read_world)),))))
        engine = runtime(trigger("later", E("mul", ("x", "y")), order=2, condition=condition),
                         trigger("first", E("set", ("x", 2)), INC, order=1),
                         variables=(("x", -1), ("y", 3)))
        result = engine.step(engine.initial(), 0)  # Neither short-circuited fact is available.
        self.assertEqual(result.fired, ("first", "later"))
        self.assertEqual(result.state.variables, (("x", 9), ("y", 3)))

    def test_signed_arithmetic_and_comparisons(self):
        for op, a, b, expected in (
            ("set", HIGH, LOW, LOW), ("add", -1, HIGH, HIGH - 1), ("sub", -1, HIGH, LOW),
            ("mul", LOW, 1, LOW), ("div", -7, 3, -2), ("div", 7, -3, -2),
            ("div", HIGH, 3, 3074457345618258602), ("mod", -7, 3, -1), ("mod", 7, -3, 1),
        ):
            with self.subTest(op=op, a=a, b=b):
                engine = runtime(trigger("calc", E(op, ("x", "y"))), variables=(("x", a), ("y", b)))
                self.assertEqual(dict(run(engine, 0)[0].state.variables)["x"], expected)
        for op, fired in (("<", False), ("<=", True), (">", False), (">=", True),
                          ("==", True), ("!=", False)):
            engine = runtime(trigger("cmp", INC, condition=C("compare", ("x", op, 0))))
            self.assertEqual(bool(run(engine, 0)[0].fired), fired)


class Atomicity(unittest.TestCase):
    def check_rollback(self, engine, code, facts=None, state=None):
        state = engine.initial() if state is None else state
        before = engine.save(state)
        with self.assertRaises(StoryError) as caught:
            engine.step(state, state.tick + 1, facts)
        self.assertEqual(caught.exception.code, code)
        self.assertIn("/triggers/", caught.exception.path)
        self.assertEqual(engine.save(state), before)

    def test_late_arithmetic_failure_discards_entire_tick(self):
        for op, left, right, code in (
            ("add", HIGH, 1, "STORY_OVERFLOW"), ("sub", LOW, 1, "STORY_OVERFLOW"),
            ("mul", HIGH, 2, "STORY_OVERFLOW"), ("div", LOW, -1, "STORY_OVERFLOW"),
            ("mod", 2, 0, "STORY_DIV_ZERO"), ("div", 2, 0, "STORY_DIV_ZERO"),
        ):
            with self.subTest(op=op):
                engine = runtime(
                    trigger("first", INC, E("signal", (TARGET,)), E("deactivate", ("other",))),
                    trigger("later", E(op, ("y", "z")), condition=C("in_area", (TARGET,))),
                    trigger("other", INC), variables=(("x", 0), ("y", left), ("z", right)))
                self.check_rollback(engine, code, FakeFacts(True))
                retried = engine.step(engine.initial(), 0, FakeFacts(False))
                self.assertEqual(retried.fired, ("first",))
                self.assertEqual(len(retried.intents), 1)

    def test_activation_tick_overflow(self):
        engine = runtime(trigger("a", E("activate", ("b", HIGH, "restart")),
                                 condition=C("timer", (1,))), trigger("b", INC, enabled=False))
        self.check_rollback(engine, "STORY_OVERFLOW", state=run(engine, 0)[0].state)

    def test_operations_and_intents_exact_budget(self):
        signal = E("signal", (TARGET,))
        engine = runtime(trigger("a", INC, signal), trigger("b", signal), budget=Budget(7, 2))
        self.assertEqual(len(run(engine, 0)[0].intents), 2)
        for budget in (Budget(6, 2), Budget(7, 1), Budget(1, 0)):
            self.check_rollback(replace(engine, budget=budget), "STORY_BUDGET")

    def test_invalid_missing_and_raising_facts(self):
        class Missing:
            def in_area(self, tick, target):
                raise LookupError(target.ref)

        engine = runtime(trigger("a", INC), trigger("b", INC, condition=C("in_area", (TARGET,))))
        for facts in (None, FakeFacts(1), FakeFacts(None), Missing()):
            self.check_rollback(engine, "STORY_FACT", facts)

    def test_ordered_intents_and_receipt_contract(self):
        signal = E("signal", (TARGET,))
        engine = runtime(trigger("z", signal), trigger("a", signal, INC, signal))
        result = run(engine, 0)[0]
        self.assertTrue(all(i.op == "signal" for i in result.intents))
        self.assertEqual([(i.tick, i.ordinal, i.trigger_id, i.effect_index) for i in result.intents],
                         [(0, 0, "a", 0), (0, 1, "a", 2), (0, 2, "z", 0)])
        receipts = tuple(Receipt(i, i.ordinal != 1, "fixture") for i in result.intents)
        result.check_receipts(receipts)
        other = replace(receipts[0], intent=replace(receipts[0].intent, tick=1))
        for bad in (receipts[:-1], receipts[::-1], receipts + receipts, (other,) + receipts[1:],
                    (receipts[1],) + receipts[1:]):
            with self.assertRaisesRegex(StoryError, "STORY_RECEIPT"):
                result.check_receipts(bad)
        with self.assertRaises(StoryError):
            Receipt(result.intents[0], 1, "fixture")


class Validation(unittest.TestCase):
    def test_specific_diagnostics_for_unknown_instructions(self):
        for cls, code in ((C, "STORY_UNKNOWN_CONDITION"), (E, "STORY_UNKNOWN_EFFECT")):
            with self.assertRaises(StoryError) as error:
                cls("future.op", ())
            self.assertEqual(error.exception.code, code)
            self.assertIn("future.op", str(error.exception))

    def test_unknown_ops_bad_arguments_and_wrong_types(self):
        for expression in (
            lambda: C("xs"), lambda: E("spawn", ()), lambda: C("not", (ALWAYS, ALWAYS)),
            lambda: C("and", ()), lambda: C("or", (ALWAYS,)), lambda: C("not", (True,)),
            lambda: C("timer", (False,)), lambda: C("timer", (-1,)), lambda: C("init", (0,)),
            lambda: C("compare", ("x", "=", 1)), lambda: C("compare", ("x", "<", 2.5)),
            lambda: C("compare", ("x", "==", True)), lambda: C("in_area", ("unit",)),
            lambda: E("signal", (TARGET, 1)), lambda: E("activate", ("a", -1, "resume")),
            lambda: E("activate", ("a", 1, "keep")), lambda: E("deactivate", ()),
            lambda: E("add", ("x", HIGH + 1)), lambda: E("div", ("x", 0)),
            lambda: E("set", ("x", False)), lambda: E("mod", ("x", 0)),
            lambda: Target("unit", "a", True), lambda: Target("unit", "", 1),
            lambda: Target(1, "a", 1), lambda: Target("unit", "a", 0),
            lambda: trigger("a"), lambda: trigger("a", INC, enabled=1),
            lambda: trigger("a", INC, order=-1), lambda: trigger("a", INC, display=True),
            lambda: trigger("a", INC, cooldown=HIGH + 1), lambda: Budget(0),
            lambda: Budget(True), lambda: Budget(1, -1), lambda: Budget(HIGH + 1),
            lambda: StorySpec((), (), "other"), lambda: StorySpec((("x", LOW - 1),), ()),
            lambda: StorySpec((("x", True),), ()), lambda: StorySpec((("a b", 0),), ()),
        ):
            with self.subTest(line=expression.__code__.co_firstlineno), self.assertRaises(StoryError):
                expression()
        for value in (None, 0, -1, True, 1.5, HIGH + 1):
            with self.subTest(limit=value), self.assertRaisesRegex(StoryError, "max_fires"):
                trigger("unbounded", INC, max_fires=value)

    def test_duplicate_and_dangling_names_even_when_unreachable(self):
        with self.assertRaisesRegex(StoryError, "duplicate trigger"):
            runtime(trigger("a", INC), trigger("a", INC))
        with self.assertRaisesRegex(StoryError, "duplicate variable"):
            runtime(variables=(("x", 0), ("x", 1)))
        for effect in (E("activate", ("absent", 0, "resume")), E("deactivate", ("absent",)),
                       E("set", ("absent", 0)), E("add", ("x", "absent"))):
            with self.assertRaisesRegex(StoryError, "STORY_REF"):
                runtime(trigger("a", effect, enabled=False))
        for args in (("missing", "==", 1), ("x", "!=", "missing")):
            with self.assertRaisesRegex(StoryError, "STORY_REF"):
                runtime(trigger("a", INC, condition=C("or", (ALWAYS, C("compare", args)))))

    def test_program_budgets(self):
        condition = ALWAYS
        for _ in range(31):
            condition = C("not", (condition,))
        runtime(trigger("depth", INC, condition=condition))
        with self.assertRaisesRegex(StoryError, "STORY_BUDGET"):
            runtime(trigger("deep", INC, condition=C("not", (condition,))))
        with self.assertRaisesRegex(StoryError, "STORY_BUDGET"):
            StorySpec((), (trigger("a", INC),) * 4097)
        with self.assertRaisesRegex(StoryError, "STORY_BUDGET"):
            StorySpec((("x", 0),) * 4097, ())
        with self.assertRaisesRegex(StoryError, "STORY_BUDGET"):
            runtime(TriggerSpec("wide", 0, 0, ALWAYS, (INC,) * 65536))

    def test_program_decoding(self):
        original = COUNTER.read_bytes()
        for raw in (original.replace(b'"n", 0', b'"n", NaN'), original + b"x", b"\xff",
                    original.replace(b'"schema"', b'"schema":"other","schema"'),
                    original.replace(b'"effects"', b'"unknown"'),
                    original.replace(b'"add"', b'"world"'), original.replace(b'"timer"', b'"or"'),
                    original.replace(b'["n", 0]', b'{"n":0}'), b"[]", b"{}"):
            with self.assertRaises(StoryError):
                load_program(raw)
        world = runtime(trigger("a", E("signal", (TARGET,)),
                                condition=C("not", (C("in_area", (TARGET,)),)))).program
        self.assertEqual(load_program(json.dumps(asdict(world)).encode()), world)

    def test_immutable_records_and_input_containers(self):
        engine = runtime(trigger("a", INC))
        state = engine.initial()
        with self.assertRaises(FrozenInstanceError):
            engine.program.triggers[0].enabled = False
        with self.assertRaises(FrozenInstanceError):
            state.triggers[0].count = 2
        for invalid in (lambda: E("add", ["x", 1]), lambda: C("always", []),
                        lambda: replace(engine.program.triggers[0], effects=[INC]),
                        lambda: replace(engine.program, variables=(["x", 0],)),
                        lambda: replace(state, triggers=list(state.triggers))):
            with self.assertRaises(StoryError):
                invalid()


class Persistence(unittest.TestCase):
    def test_replay_and_restore_across_every_boundary(self):
        engine = runtime(program=load_program(COUNTER.read_bytes()))
        expected = run(engine, 13)
        self.assertEqual(expected, run(engine, 13))
        for i, state in enumerate([engine.initial()] + [r.state for r in expected]):
            with self.subTest(tick=state.tick):
                raw = engine.save(state)
                self.assertEqual(raw, json.dumps(asdict(state), sort_keys=True,
                                                separators=(",", ":")).encode())
                restored = engine.restore(raw)
                self.assertEqual(engine.save(restored), raw)
                self.assertEqual(run(engine, 13, restored), expected[i:])

    def test_sibling_forks_have_independent_timers_facts_and_intents(self):
        condition = C("and", (C("timer", (1,)), C("in_area", (TARGET,))))
        engine = runtime(trigger("a", INC, E("signal", (TARGET,)), condition=condition, max_fires=2))
        parent = run(engine, 0)[0].state
        raw = engine.save(parent)
        a, b = engine.fork(parent), engine.fork(parent)
        r1 = engine.step(a, 1, FakeFacts(True))
        r2 = engine.step(b, 1, FakeFacts(False))
        self.assertEqual(engine.save(parent), raw)
        self.assertEqual(r1.state.variables, (("x", 1),))
        self.assertEqual(r2.state.variables, (("x", 0),))
        self.assertEqual((r1.state.triggers[0].elapsed, r2.state.triggers[0].elapsed), (0, 1))
        self.assertEqual((len(r1.intents), len(r2.intents)), (1, 0))
        self.assertEqual(engine.step(b, 1, FakeFacts(True)), r1)
        self.assertEqual(engine.step(engine.restore(raw), 1, FakeFacts(True)), r1)

    def test_reject_wrong_identity_or_program(self):
        engine = runtime(trigger("a", INC))
        state = engine.initial()
        for name, value in (("scenario_digest", "a" * 64), ("program_digest", "b" * 64),
                            ("manifest_digest", "c" * 64), ("contract_version", "future"),
                            ("context_id", "another")):
            binding = replace(engine.binding, **{name: value})
            bad = replace(state, binding=binding)
            with self.subTest(name=name), self.assertRaisesRegex(StoryError, "STORY_BINDING"):
                engine.step(bad, 0)
            with self.assertRaisesRegex(StoryError, "STORY_BINDING"):
                engine.restore(json.dumps(asdict(bad), sort_keys=True, separators=(",", ":")).encode())
        with self.assertRaisesRegex(StoryError, "STORY_BINDING"):
            replace(engine, program=runtime(trigger("b", INC)).program)
        for field, value in (("scenario_digest", "z"*64), ("program_digest", None),
                             ("manifest_digest", "abc"), ("context_id", "")):
            with self.assertRaises(StoryError):
                replace(engine.binding, **{field: value})

    def test_invalid_snapshots_and_noncanonical_bytes(self):
        engine = runtime(trigger("a", INC))
        state = run(engine, 0)[0].state
        raw = engine.save(state)
        for bad in (raw + b"\n", b"{", raw.replace(b'"tick":0', b'"tick":1,"tick":0'),
                    raw.replace(b'"tick":0', b'"tick":false'), raw.replace(b'"x",1', b'"x",1.0'),
                    b"\xff", raw.replace(b'"count":1', b'"count":2'), raw.replace(b'"x"', b'"y"'),
                    raw.replace(b'"starts_at":null', b'"starts_at":1'), b'{"schema":"x"}',
                    raw.replace(b'"last_fire":0', b'"last_fire":1'), raw.replace(b'"id":"a"', b'"id":"b"'),
                    raw.replace(b'"elapsed":0', b'"elapsed":1'), raw.replace(b'"tick":0', b'"tick":-1'),
                    raw.replace(b'"sim.story_state.v1"', b'"sim.story_state.v2"')):
            with self.subTest(bad=bad[:32]), self.assertRaises(StoryError):
                engine.restore(bad)
        self.assertEqual(engine.save(state), raw)

    def test_save_structure_and_size_budgets(self):
        engine = runtime(trigger("a", INC))
        data = asdict(engine.initial())
        for field in ("triggers", "variables"):
            oversized = {**data, field: data[field] * 4097}
            with self.assertRaisesRegex(StoryError, "STORY_BUDGET"):
                engine.restore(json.dumps(oversized).encode())
        with self.assertRaisesRegex(StoryError, "STORY_BUDGET"):
            engine.restore(b" " * (4 * 1024 * 1024 + 1))

    def test_hash_seeds_and_standalone_import(self):
        code = """
import dataclasses, json, sys
from pathlib import Path
sys.path.insert(0, 'sim')
import story as s
p = s.load_program(Path('tests/fixtures/story_runtime/counter.json').read_bytes())
target = s.Target('unit.blue', 'area.center', 1)
emit = s.EffectSpec('signal', (target,))
extra = tuple(s.TriggerSpec(k, 0, 0, s.ConditionSpec('always'), (emit,)) for k in ('B','A'))
p = dataclasses.replace(p, triggers=extra+p.triggers)
r = s.StoryRuntime(p, s.Binding('a'*64, p.program_digest, None, 'fixture.v1', 'context'))
state = r.initial()
print(hash('seed check'))
for tick in range(12):
    result = r.step(state, tick)
    print(json.dumps(dataclasses.asdict(result), sort_keys=True))
    print(r.save(result.state))
    state = r.restore(r.save(result.state))
assert not any(n in ('sim', 'tools') or n.startswith(('sim.', 'tools.')) for n in sys.modules)
"""
        outputs = []
        for seed in ("1", "17", "999"):
            outputs.append(subprocess.check_output(
                [sys.executable, "-S", "-B", "-X", "utf8", "-c", code], cwd=ROOT,
                env={"PYTHONHASHSEED": seed}).split(b"\n", 1))
        self.assertEqual(len({seed for seed, _ in outputs}), 3)
        self.assertEqual(len({data for _, data in outputs}), 1)
