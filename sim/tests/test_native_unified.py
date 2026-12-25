"""One library, every module: switches, reports, gates, and real Studio battles across engines.

The comparisons need a library built from this tree:

    SIM_NATIVE_LIBRARY=/absolute/path/to/library python -m unittest sim.tests.test_native_unified
"""
from __future__ import annotations

from contextlib import nullcontext
import os
from pathlib import Path
import unittest

from sim import native
from sim.native import ai, combat, command, economy, evidence, research, unified, unified_check
from sim.studio.branch import freeze, restore
from sim.tests.test_studio_branch import ARENA, BLASTS, MATCH, SCRIPTED, Case, signature

LIBRARY = os.environ.get("SIM_NATIVE_LIBRARY")
needs_library = unittest.skipUnless(LIBRARY, "set SIM_NATIVE_LIBRARY to a library built from sim/native")


def row(calls, completed=None, enabled=True):
    return dict(enabled=enabled, backend="rust", calls=calls, completed=completed, fallback={})


class GateTests(unittest.TestCase):
    """The check's own rules. No library, and nothing here stands for a native result."""

    def test_unknown_and_repeated_names_are_refused_before_anything_loads(self):
        for names in (("core", "core"), ("sight",)):
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, "distinct names"):
                with unified.use_modules("/nowhere", names):
                    self.fail("opened")

    def test_a_module_that_was_not_called_or_finished_nothing_is_uncovered(self):
        needed = unified_check.NEEDS["harvest"]["economy"]
        full = dict.fromkeys(needed, 1)
        report = dict(economy=row(full, full), command=row({}, {}, enabled=False))
        self.assertEqual(unified_check.uncovered("harvest", ("economy",), report), [])
        report["economy"] = row(dict(full, gather=0), full)
        self.assertEqual(unified_check.uncovered("harvest", ("economy",), report), ["economy.gather"])
        report["economy"] = row(full, dict.fromkeys(needed, 0))
        self.assertEqual(unified_check.uncovered("harvest", ("economy",), report),
                         ["economy: nothing completed"])

    def test_command_may_stand_in_for_research_admission_only_when_it_did_the_work(self):
        calls = dict(admit=0, profile=1, convert=1, reach=1)
        for done, missing in (({"research": 2}, []), ({}, ["research.admit"])):
            report = dict(research=row(calls, calls), command=row({}, done))
            with self.subTest(done=done):
                self.assertEqual(unified_check.uncovered("deadline", ("research",), report), missing)
                self.assertEqual(unified_check.unused([dict(engine="all", kernels=report)]), missing)

    def test_the_first_differing_tick_and_part_are_named(self):
        rows = [(1, dict(a=1, b=2)), (2, dict(a=3, b=4))]
        self.assertIsNone(unified_check.first_difference(rows, rows))
        self.assertEqual(unified_check.first_difference(rows, [rows[0], (2, dict(a=3, b=5))]),
                         dict(tick=2, parts=["b"]))
        self.assertEqual(unified_check.first_difference(rows, [rows[0], (2, dict(a=3))]),
                         dict(tick=2, parts=["b"]))
        self.assertEqual(unified_check.first_difference(rows, rows[:1]), dict(tick=2, parts=["length"]))

    def test_every_module_has_a_scene_and_a_run(self):
        self.assertEqual({m for needs in unified_check.NEEDS.values() for m in needs}, set(unified.MODULES))
        self.assertLessEqual({(s, "all") for s in unified_check.SCENES}, set(unified_check.pairs()))

    def test_the_deadline_scene_shows_what_it_claims(self):
        _, facts, _ = unified_check.reference("deadline")
        self.assertEqual(len(facts), 9)     # ``reference`` raises when one of them is false


@needs_library
class SwitchTests(unittest.TestCase):
    CURRENT = dict(core=native.current, command=command.current, combat=combat.current,
                   research=research.current, economy=economy.current, ai=ai.current_ai)

    def on(self):
        return {name for name, current in self.CURRENT.items() if current() is not None}

    def test_each_module_turns_on_alone_and_off_again(self):
        self.assertEqual(self.on(), set())
        for names in (*((name,) for name in unified.MODULES), unified.MODULES):
            with self.subTest(names=names):
                with unified.use_modules(LIBRARY, names) as kit:
                    self.assertEqual(self.on(), set(names))
                    report = kit.report()
                self.assertEqual({k for k, v in report.items() if v["enabled"]}, set(names))
                self.assertEqual({v["backend"] for v in report.values()}, {"python"})     # nothing was called
                self.assertEqual(self.on(), set())

    def test_an_error_inside_turns_everything_off(self):
        with self.assertRaises(KeyError), unified.use_modules(LIBRARY):
            raise KeyError("stop")
        self.assertEqual(self.on(), set())

    def test_provenance_describes_the_file(self):
        facts = unified.provenance(LIBRARY)
        self.assertEqual(facts["library_bytes"], Path(LIBRARY).stat().st_size)
        self.assertEqual(facts["versions"]["ai"], ai.AI_VERSION)
        self.assertRegex(facts["library"]["sha256"], "^[0-9a-f]{64}$")
        self.assertEqual(facts["library"]["problems"], [], "rebuild the library from this checkout")

    def test_the_source_identity_covers_every_rust_file(self):
        root = Path(evidence.__file__).parent
        files = {p.relative_to(root).as_posix() for p in root.glob("src/**/*.rs")} - {"src/ai/tests.rs"}
        self.assertEqual(set(evidence.SOURCES), files | {"Cargo.toml"})
        self.assertEqual(len(evidence.SOURCES), len(set(evidence.SOURCES)))


@needs_library
class StudioTests(Case):
    """Battles built as the page builds them. The restore points move between engines."""

    def test_saved_battles_go_on_equally_in_either_engine(self):
        for name, config, ticks, more in (("arena", ARENA, 34, 24), ("blasts", BLASTS, 20, 24),
                                          ("match", MATCH, 40, 16), ("scripts", SCRIPTED, 40, 16)):
            with self.subTest(case=name):
                signed, points = {}, {}
                for engine in ("python", "rust"):
                    with self.engine(engine):
                        battle = self.fresh(config)
                        battle.advance(ticks)
                        self.assertFalse(battle.error)
                        points[engine] = freeze(battle)
                        signed[engine] = [signature(battle), *self.go_on(battle, more)]
                self.assertEqual(signed["rust"], signed["python"])
                self.assertEqual(points["rust"].state, points["python"].state)
                for engine, other in (("python", "rust"), ("rust", "python")):
                    with self.engine(engine):
                        copy = restore(points[other], self.fresh(config))
                        self.assertEqual([signature(copy), *self.go_on(copy, more)], signed["python"])

    def engine(self, name):
        return unified.use_modules(LIBRARY) if name == "rust" else nullcontext()

    def go_on(self, battle, ticks):
        out = []
        for _ in range(ticks):
            if battle.closed:
                break
            battle.advance(1)
            out.append((battle.world.checksum(), battle.snapshot()))
        self.assertFalse(battle.error)
        return [*out, signature(battle)]


@needs_library
class SceneTests(unittest.TestCase):
    """The two mixed scenes on all modules. The command line check runs every scene and engine."""

    def run_scene(self, scene):
        rows, _, _ = unified_check.reference(scene)
        result = unified_check.compare(LIBRARY, scene, "all", rows)
        self.assertEqual((result["differences"], result["uncovered"]), ({}, []))
        self.assertTrue(result["ok"])

    def test_deaths_and_expiring_jobs_on_one_tick(self):
        self.run_scene("deadline")

    def test_a_script_and_the_built_in_policy_with_every_module(self):
        self.run_scene("mixed")


if __name__ == "__main__":
    unittest.main()
