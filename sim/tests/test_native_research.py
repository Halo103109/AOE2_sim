"""Optional native research kernels: opt-in, refusals, fallbacks and public fixtures.

The first two classes need no library: a small stand-in returns fixed statuses. Set
SIM_RESEARCH_LIBRARY to the absolute path of a library built from sim/native to run
the real kernels against Python as well.
"""
from __future__ import annotations

from contextlib import nullcontext
import os
from types import SimpleNamespace
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.native import NativeAPI, research_check, use_native
from sim.native.research import _SIGNATURES, Unsupported, current, use_research
from sim.per.host_catalog import Catalog
from sim.progression import reachable_items

LIBRARY = os.environ.get("SIM_RESEARCH_LIBRARY")
BASE = ("aoes_visible", "aoes_straight", "aoes_route", "aoes_advance")


def fake(status=-3, version=1, **kernels):
    """A stand-in library. Without ``version`` it looks like one built before this module."""
    lib = SimpleNamespace(**{name: None for name in BASE})
    if version is not None:
        lib.aoes_research_version = lambda: version
        for name in _SIGNATURES:
            setattr(lib, "aoes_research_" + name, kernels.get(name) or (lambda *args: status))
    return NativeAPI("fake", lib, {name: None for name in BASE})


def town(rules=None, **slot):
    w = World(Grid.plain(36, 28), [Slot(1, **{"age": 3, "stock": (900,) * 4, **slot}), Slot(2)],
              hz=2, trace=True, rules=rules)
    return w, w.spawn(1, "range", (8.5, 8.5)), w.spawn(1, "archer", (12.5, 12.5), hp=9)


class OptInTest(unittest.TestCase):
    def test_python_is_the_default_and_the_context_is_restored(self):
        self.assertIsNone(current())
        with use_research(fake()) as outer:
            with use_research(fake()) as inner:
                self.assertIs(current(), inner)
            self.assertIs(current(), outer)
        self.assertIsNone(current())

    def test_missing_old_and_foreign_libraries_are_refused(self):
        for api, error in ((None, TypeError), ("lib.so", TypeError), (fake(version=None), RuntimeError),
                           (fake(version=2), RuntimeError)):
            with self.subTest(api=api), self.assertRaises(error):
                with use_research(api):
                    self.fail("entered")
            self.assertIsNone(current())
        with self.assertRaises(TypeError):
            use_research(fake(), strict=1).__enter__()


class FallbackTest(unittest.TestCase):
    def play(self, context):
        with context as research:
            w, site, _ = town()
            receipts = w.issue({1: [Order(site, "research", item="crossbows")]})
            w.advance(until=40)
            items = reachable_items(w.rules, "", max_age=3)
        return (w.checksum(), w.events, receipts, items), research

    def test_refused_kernels_run_python_and_are_counted(self):
        expected, _ = self.play(nullcontext())
        got, research = self.play(use_research(fake(-3)))
        self.assertEqual(got, expected)
        self.assertEqual({k.split("/")[0] for k in research.fallbacks}, set(_SIGNATURES))
        self.assertTrue(all(k.endswith("/unsupported") for k in research.fallbacks))
        self.assertEqual(sum(research.calls.values()), sum(research.fallbacks.values()))
        self.assertFalse(any(research.completed.values()))

    def test_strict_mode_raises_instead(self):
        with use_research(fake(-3), strict=True) as research, self.assertRaises(Unsupported):
            Rules.load().profile()
        self.assertEqual(research.fallbacks, {"profile/unsupported": 1})

    def test_broken_statuses_are_never_hidden(self):
        for status in (-1, 0, 7, None, True):
            with self.subTest(status=status), use_research(fake(status)), self.assertRaises(RuntimeError):
                Rules.load().profile()

    def test_values_outside_the_exact_range_never_reach_the_library(self):
        raw = Rules.load().export()
        raw["types"]["knight"]["hp"] = 2**53 + 1
        rules = Rules.from_dict(raw)
        with use_research(fake(1)) as research:
            self.assertEqual(rules.profile()[0]["knight"].hp, 2**53 + 1)
        self.assertEqual(research.calls["profile"], 0)
        self.assertEqual(research.fallbacks, {"profile/integer_range": 1})

    def test_unknown_names_keep_the_python_exception(self):
        rules = research_check.rules()
        for civ, techs in (("nobody", ()), ("", ("nothing",)), ("cavalry", ("loom", "nothing"))):
            with self.subTest(civ=civ, techs=techs):
                with self.assertRaises(ValueError) as plain:
                    rules.profile(civ, techs)
                with use_research(fake(1), strict=True) as research:
                    with self.assertRaises(ValueError) as native:
                        rules.profile(civ, techs)
                self.assertEqual(str(native.exception), str(plain.exception))
                self.assertEqual((research.calls["profile"], research.fallbacks), (0, {"profile/invalid": 1}))

    def test_an_accepted_order_is_still_paid_by_python(self):
        w, site, _ = town(stock=(10, 0, 0, 0))
        with use_research(fake(admit=lambda *args: 0)):
            receipt, = w.issue({1: [Order(site, "research", item="crossbows")]})
        self.assertEqual(receipt[2], "resources")
        self.assertEqual((w.players[1].stock, w.units[site].queue), ([10, 0, 0, 0], []))

    def test_a_failed_conversion_leaves_every_unit_alone(self):
        w, site, archer = town()
        w.issue({1: [Order(site, "research", item="crossbows")]})
        w.advance(until=34.5)
        with use_research(fake(convert=lambda *args: -1)), self.assertRaises(RuntimeError):
            w.step()
        self.assertEqual((w.units[archer].kind, w.units[archer].hp), ("archer", 9))

    def test_the_comparison_notices_a_wrong_answer(self):
        def kernel():
            return use_research(fake(admit=lambda *args: 4))
        with self.assertRaisesRegex(AssertionError, "contention frame 0"):
            research_check.lockstep(research_check.contention, research_check.rules(), kernel)


class FixtureTest(unittest.TestCase):
    """The fixtures hold in plain Python, so they also describe the reference behaviour."""

    def backends(self):
        yield nullcontext()
        if LIBRARY:
            with use_native(LIBRARY) as api:
                yield use_research(api, strict=True)

    def test_every_fixture_still_covers_its_cases(self):
        for name, case in research_check.CASES.items():
            with self.subTest(case=name):
                self.assertGreater(research_check.lockstep(case, research_check.rules(), nullcontext), 50)

    def test_catalog_ranks_1258_and_35_follow_an_upgrade(self):
        rules = research_check.rules()
        rows = [("ram", 1258), ("battering_ram", 35)]
        catalog = Catalog(rules, dict(schema="sim.catalog.index.v1",
                                      types={name: {"id": code} for name, code in rows}, techs={},
                                      lines={"-291": [dict(key=name, id=code) for name, code in rows]}))
        for backend in self.backends():
            with backend:
                w, _, _ = town(rules)
                shop = w.spawn(1, "workshop", (18.5, 18.5))
                w.spawn(1, "town_center", (5, 22))
                full = rules.types["ram"].hp
                ram = w.spawn(1, "ram", (22.5, 8.5), hp=full / 2)
                enemy = w.spawn(2, "ram", (30.5, 8.5))
                w.issue({1: [Order(shop, "research", item="capped_ram"), Order(ram, "move", point=(24.5, 8.5))]})
                w.issue({1: [Order(shop, "train", item="ram")]})
                w.advance(until=2)
                self.assertEqual([catalog.ids[w.units[k].kind] for k in (ram, enemy)], [35, 1258])
                self.assertEqual(w.units[ram].hp, rules.types["battering_ram"].hp / 2)
                self.assertEqual(w.units[ram].order.verb, "move")
                job, = w.units[shop].queue
                self.assertEqual((job.item, job.pop, job.spent), ("battering_ram", 2, rules.types["ram"].cost))
                self.assertEqual(w.players[1].reserved, 2)
                self.assertEqual(catalog.object_ids(-291), (1258, 35))

    @unittest.skipUnless(LIBRARY, "set SIM_RESEARCH_LIBRARY to a library built from sim/native")
    def test_native_kernels_match_python(self):
        report = research_check.check(LIBRARY, seconds=30, documents=5)
        self.assertTrue(report["ok"])
        self.assertTrue(all(report["research"]["completed"].values()), report)


if __name__ == "__main__":
    unittest.main()
