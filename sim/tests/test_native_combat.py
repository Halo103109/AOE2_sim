"""Native combat settlement: loading, refusals and strict equality with Python.

Tests of the kernel itself need a library built from these sources. They are skipped
unless SIM_NATIVE_LIBRARY holds its absolute path:

    SIM_NATIVE_LIBRARY=/abs/libaoes_native.so python -m unittest sim.tests.test_native_combat
"""
from __future__ import annotations

from collections import Counter
from contextvars import Context
import os
from random import Random
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sim import Grid, Order, Rules, Slot, World, combat
from sim.battlefield import Battlefield
from sim.bursts import SCHEMA as BURSTS
from sim.deviation import miss_point
from sim.native import current as native_current, use_native
from sim.native import combat as native
from sim.native import combat_check as check
from sim.native.combat import UnsupportedCombat, current, use_combat
from sim.projectiles import Flight
from sim.rules import Spec
from sim.tests import studio_shots

LIBRARY = os.environ.get("SIM_NATIVE_LIBRARY")
compiled = unittest.skipUnless(LIBRARY, "set SIM_NATIVE_LIBRARY to a library built from these sources")


class FakeLibrary:
    """ctypes.CDLL stand-in with only the given functions."""

    def __init__(self, **functions):
        for name, fn in functions.items():
            def call(*args, fn=fn):
                return fn(*args)
            setattr(self, name, call)


def complete(**changes):
    functions = dict(aoes_version=lambda: 1, aoes_combat_version=lambda: 1,
                     **{f"aoes_combat_{k}": lambda *args: 1 for k in native._SIGNATURES})
    return FakeLibrary(**{**functions, **changes})


def fuzz_world(seed):
    """A small random fight that mixes every covered module, number type and relation."""
    r = Random(seed)
    number = lambda a, b: r.choice((r.randint(a, b), round(r.uniform(a, b), r.choice((1, 3, 9)))))
    paired = r.random() < .5
    kinds = {}
    mobile = ("archer", "skirmisher", "militia", "knight", "spearman", "ram")
    for kind in (*mobile, "tower", "house"):
        row = dict(armor=number(0, 4), shield=number(0, 4), hp=r.randint(8, 90))
        if kind != "house":
            row.update(attack=number(1, 14), windup=r.choice((0, .3)), reload=r.choice((.4, 1, 1.7)),
                       bonus=[[g, number(0, 9)] for g in r.sample(("infantry", "building", "archer", "knight"), 2)])
        if kind in ("archer", "skirmisher", "tower"):
            row.update(projectile=r.choice((2, 5.5, 9)), accuracy=r.choice((0, .4, .8, 1)), reach=r.choice((4, 6.5)))
        if paired:
            classes = r.sample(range(1, 9), 4)
            row["armors"] = [[c, number(-2, 5)] for c in classes]
            if kind != "house":
                row["attacks"] = [[c, number(0, 9)] for c in r.sample(range(1, 9), r.randint(1, 5))]
        kinds[kind] = row
    systems = {}
    if r.random() < .75:
        def missile():
            mode = r.choice(("line", "line", "ground", "pierce"))
            return dict(mode=mode, radius=r.choice((0, .1, 1)), spread=r.choice((.1, .5, 1)),
                        incidental=r.choice((0, 1, .5, .333)), lead=r.random() < .5,
                        extension=0 if mode == "ground" else r.choice((0, 1, 2.5)))
        systems["projectiles"] = dict(default=r.choice((None, missile())),
                                      weapons={k: missile() for k in ("archer", "skirmisher") if r.random() < .7})
    if r.random() < .75:
        def blast():
            radius, friendly, splash = r.choice((.6, 1.5, 2)), r.choice(("none", "own", "all")), r.random() < .6
            row = dict(radius=radius, inner_radius=r.choice((0, .4)), falloff=r.choice(("linear", "quadratic")),
                       scale=r.choice((1, .7)), edge_scale=r.choice((0, .25)), friendly_fire=friendly,
                       on_miss="splash" if splash else "none", min_damage=r.choice((0, 1, 2.5)),
                       distance=r.choice(("edge", "center")),
                       target_groups=r.sample(("mobile", "structures", "land", "infantry", "ram"), r.choice((0, 2))))
            if friendly != "none":
                row.update(friendly_scale=r.choice((.5, 1)), self_damage=r.random() < .5)
            if splash:
                row["miss_scale"] = r.choice((.4, 1))
            return row
        flights = systems.get("projectiles", {})
        safe = [k for k in ("archer", "skirmisher", "ram", "militia")
                if (flights.get("weapons", {}).get(k) or flights.get("default") or {}).get("mode") != "pierce"]
        systems["battlefield"] = dict(weapons={k: blast() for k in safe if r.random() < .6})
        if r.random() < .7:
            systems["battlefield"]["elevation"] = dict(high_multiplier=1.25, low_multiplier=.75,
                                                       threshold=r.choice((0, .5)), min_damage=r.choice((0, 1, 2)))
    if r.random() < .4:
        systems["auras"] = dict(effects=[dict(
            name="a", source=r.choice(("knight", "tower")), targets=["archer", "militia", "knight"], radius=4,
            relation=r.choice(("own", "enemy")), attack=r.choice((1, -.7)), stack="add", max_sources=2)])
    if r.random() < .4:
        fixed = "rule" if paired else r.choice(("rule", 3, 4.5))
        systems["bursts"] = dict(schema=BURSTS, weapons={r.choice(("archer", "knight")): dict(
            source="fuzz", interrupt=r.choice(("cancel", "commit")),
            stream=dict(every=.1, count=3, shots=r.randint(1, 2), attack=fixed))})
    if r.random() < .3:
        systems["incoming"] = dict(threats="damage")
    if r.random() < .5:
        systems["timing"] = {}
    slots = [Slot(1, team=1, age=3, facing=r.choice((0, 1))), Slot(4, team=1, age=3), Slot(9, age=3, facing=0)]
    heights = [[r.randint(0, 3) for _ in range(18)] for _ in range(14)]
    w = World(Grid(["." * 18] * 14, heights), slots, rules=check.rules(kinds), hz=r.choice((4, 5, 10)),
              seed=seed, systems=systems, victory=r.choice(("sandbox", "last_standing")))
    w.spawn(9, "tower", (12, 6), garrison=r.randint(0, 5))
    w.spawn(1, "house", (4, 10))
    for owner, x in ((1, 5), (4, 7), (9, 11)):
        units = []
        for _ in range(7):
            pos = (x + r.randint(-1, 1), r.randint(2, 11)) if r.random() < .3 else (x + r.random(), r.uniform(2, 12))
            if w.grid.allows(pos, "land"):
                units.append(w.spawn(owner, r.choice(mobile), pos))
        check.assault(w, owner, units, (9.5, 7))
    return w


def fuzz_orders(w):
    r = Random(f"{w.seed}/{w.tick}")
    if r.random() > .3:
        return {}
    return {p: [Order(u.id, r.choice(("move", "assault")), point=(r.uniform(2, 15), r.uniform(2, 12)))
                for u in check.alive(w, p) if r.random() < .3] for p in w.players}


def volley(seed, shots=60):
    """A tick with many hand-made missiles over a crowd that is still moving."""
    r = Random(seed)
    w = check.SCENES["area_missiles"].build(seed)
    field = w.systems.projectiles
    for cfg in (dict(mode="pierce", incidental=1), dict(mode="line", incidental=.5), dict(mode="ground", radius=.3)):
        field.weapons[r.choice(("militia", "house", "knight"))] = type(field.weapons["archer"]).parse(cfg)
    w.tick = 9
    field.begin(w)
    for u in w.units.values():
        if w.spec(u).speed:
            u.x, u.y = u.x + r.uniform(-.6, .6), u.y + r.choice((0, r.uniform(-.6, .6)))
    units = list(w.units.values())
    for i in range(shots):
        kind = r.choice(tuple(field.weapons))
        source, target = r.choice(units), r.choice(units)
        spot = lambda: r.choice((r.choice(units).pos, (r.uniform(5, 20), r.uniform(3, 15)), (r.randint(5, 20), 8)))
        start = r.randint(5, 8)
        duration = r.choice((r.uniform(.2, 6), float(r.randint(1, 5)), 1e-12))
        due = start + max(1, int(-(-duration // 1)))
        if due < 9 and r.random() < .9:
            due, duration = 9, 9.0 - start
        w.shots.append(Flight(due, source.id, source.owner, kind, target.id, r.choice((3, 2.5, 200)), spot(),
                              field.weapons[kind].radius, start, i, spot(), duration, w.spec(source),
                              tuple(u.id for u in r.sample(units, r.choice((0, 0, 2))))))
    return w


def fuzz(kernel, seeds, ticks=30):
    seen = Counter()
    for seed in seeds:
        scene = check.Scene(fuzz_world, ticks, lambda w: {}, fuzz_orders)
        python, other = fuzz_world(seed), fuzz_world(seed)
        try:
            check.march(kernel, python, other, scene, ticks)
        except Exception as exc:
            raise AssertionError(f"fuzz seed {seed}: {exc}") from exc
        seen.update(python.counts)
    return seen


class LoadingTests(unittest.TestCase):
    def test_python_is_the_default_and_use_native_does_not_change_that(self):
        self.assertIsNone(current())
        old = FakeLibrary(aoes_version=lambda: 1, **{k: lambda *a: 1 for k in
                          ("aoes_visible", "aoes_straight", "aoes_route", "aoes_advance")})
        with patch("ctypes.CDLL", return_value=old), use_native(os.path.abspath("old.so")) as api:
            self.assertIs(native_current(), api)
            self.assertIsNone(current())
            self.assertEqual(set(api.calls), {"visible", "straight", "route", "advance"})

    def test_an_older_library_is_refused_by_name(self):
        old = FakeLibrary(aoes_version=lambda: 1)
        with patch("ctypes.CDLL", return_value=old), self.assertRaisesRegex(RuntimeError, "no combat settlement"):
            with use_combat(os.path.abspath("old.so")):
                pass
        self.assertIsNone(current())

    def test_other_versions_and_untrusted_paths_are_refused(self):
        for changes in (dict(aoes_version=lambda: 2), dict(aoes_combat_version=lambda: 2)):
            with patch("ctypes.CDLL", return_value=complete(**changes)):
                with self.assertRaisesRegex(RuntimeError, "versions"), use_combat(os.path.abspath("x.so")):
                    pass
        with patch("ctypes.CDLL") as load:
            for path in ("x.so", "", "//host/x.so"):
                with self.assertRaises(ValueError), use_combat(path):
                    pass
            for path in (b"/x.so", None):
                with self.assertRaises(TypeError), use_combat(path):
                    pass
            with self.assertRaises(TypeError), use_combat(os.path.abspath("x.so"), fallback=1):
                pass
            load.assert_not_called()

    def test_loading_alone_is_not_enough(self):
        """A library that answers but computes nothing fails the self-check."""
        with patch("ctypes.CDLL", return_value=complete()):
            with self.assertRaisesRegex(RuntimeError, "differs from this Python"):
                with use_combat(os.path.abspath("hollow.so")):
                    pass
        broken = complete(aoes_combat_damage=lambda *args: -1)
        with patch("ctypes.CDLL", return_value=broken), self.assertRaisesRegex(RuntimeError, "status -1"):
            with use_combat(os.path.abspath("broken.so")):
                pass
        self.assertIsNone(current())


class SceneTests(unittest.TestCase):
    def test_every_scene_exercises_what_it_claims_in_plain_python(self):
        for name, scene in check.SCENES.items():
            with self.subTest(name):
                w = scene.build(7)
                while w.tick < scene.ticks and w.outcome is None:
                    check.advance(w, scene.orders(w))
                proof = scene.proof(w)
                self.assertTrue(proof and all(proof.values()), proof)


@compiled
class NativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with use_combat(LIBRARY) as cls.kernel:
            pass

    def test_scenes_and_engine_swaps(self):
        for name in check.SCENES:
            with self.subTest(name):
                row = check.compare(self.kernel, name)
                self.assertGreater(row["calls"]["settle"], 0)
        self.assertEqual(self.kernel.fallbacks, {})

    def test_session_bytes_survive_engine_changes(self):
        for name in ("crossfire.json", "bursts.json"):
            self.assertGreater(check.resume(self.kernel, name)["ticks"], 0)

    def test_script_match_snapshots_are_identical(self):
        """The direct state snapshot names the engine sources and the whole state."""
        from sim.per import host_snapshot
        from sim.tests.test_host_snapshot import follow, make
        plain = make()
        plain_rows = follow(plain, 30)
        with use_combat(self.kernel):
            before = self.kernel.calls["settle"]
            ours = make()
            self.assertEqual(follow(ours, 30), plain_rows)
            self.assertGreater(self.kernel.calls["settle"], before)
            blob = host_snapshot.dumps(ours)
            self.assertEqual(blob, host_snapshot.dumps(plain))
            again = follow(host_snapshot.loads(make(), blob), 45)
        self.assertEqual(again, follow(plain, 45))

    def test_studio_sees_the_same_explosions(self):
        """Issue 72: source, kind and exploded were lost, or the whole row of an instant shot."""
        expected = {"dud": ("miss", False), "empty": ("miss", True), "stray": ("indirect", True),
                    "researched": ("hit", True), "instant": ("hit", True), "disarmed": ("hit", True), "default": ("hit", True),
                    "legacy": ("hit", True), "legacy_dud": ("miss", False), "melee": ("hit", True)}
        for name in studio_shots.FIGHTS:
            with self.subTest(name):
                python = studio_shots.film(name)
                before = self.kernel.calls["settle"]
                with use_combat(self.kernel):
                    native = studio_shots.film(name)
                self.assertEqual(native, python)
                rows = [hit for step in native["steps"] for hit in step["frame"].get("impacts", ())]
                self.assertEqual([(r["result"], r["exploded"]) for r in rows],
                                 [expected[name]] if name in expected else [])
                self.assertTrue(all({"source", "kind", "point", "radius"} <= r.keys() for r in rows))
                self.assertEqual(self.kernel.calls["settle"] > before, name in expected)
        self.assertEqual(self.kernel.fallbacks, {})

    def test_random_fights(self):
        seen = fuzz(self.kernel, range(12))
        for kind in ("damage", "miss", "impact", "death", "flight_end", "burst"):
            self.assertTrue(seen[kind], kind)

    def test_dense_missile_geometry(self):
        results = Counter()
        for seed in range(40):
            a, b = volley(seed), volley(seed)
            combat.resolve(a)
            with use_combat(self.kernel):
                combat.resolve(b)
            for part in ("events", "shots", "units"):
                self.assertEqual(repr(getattr(a, part)), repr(getattr(b, part)), (seed, part))
            self.assertEqual(repr(a.systems.projectiles.impacts), repr(b.systems.projectiles.impacts))
            results.update(e["result"] for e in check.rows(a, "impact"))
        self.assertEqual(set(results), {"hit", "indirect", "miss"})

    def test_both_kernels_together(self):
        scene = check.SCENES["area_missiles"]
        a, b = scene.build(3), scene.build(3)
        with use_native(LIBRARY) as api:
            check.march(self.kernel, a, b, scene, 25)
        self.assertGreater(api.calls["advance"], 0)

    def test_damage_values_and_types(self):
        r = Random(5)

        def spec():
            v = lambda: r.choice((r.randint(-3, 130), r.uniform(-1, 9), r.randint(0, 40) / 8))
            pos = lambda: abs(v())
            few = lambda f: tuple((k, f()) for k in r.sample(range(1, 7), r.randint(0, 5)))
            names = tuple((k, pos()) for k in r.choices(("g", "s", "other"), k=r.randint(0, 5)))
            return Spec("s", 5, group="g", attack=pos(), armor=v(), shield=v(), pierce=r.random() < .5,
                        bonus=names, attacks=few(v), armors=few(v))
        for _ in range(3000):
            a, b = spec(), spec()
            self.assertEqual(repr(self.kernel.damage(a, b)), repr(combat.damage(a, b)))

    def test_rounding_and_scatter(self):
        r = Random(6)
        grid = Grid(["....", "...."], [[0, 1, 2, 3], [3, 2, 0, 1]])
        w = SimpleNamespace(grid=grid)
        for _ in range(3000):
            bf = Battlefield(dict(elevation=dict(high_multiplier=1 + r.random(), low_multiplier=1 - r.random() / 2,
                                                 min_damage=r.choice((0, 1, .1)))))
            a, b = ((r.choice((r.uniform(0, 4), r.randint(0, 3))), r.uniform(0, 2)) for _ in range(2))
            amount = r.choice((r.randint(1, 500), r.uniform(0, 30), r.randint(1, 99999) / 1024, r.uniform(0, 1e9)))
            got = self.kernel._elevate(self.kernel._elevation(bf, grid), a, b, amount)
            self.assertEqual(repr(got), repr(bf.adjust_at(w, a, b, amount)))
            draw = dict(spread=r.uniform(0, 2), angle=r.random(), radial=r.random(), facing=r.choice((1, -1)))
            self.assertEqual(self.kernel.miss_point(a, b, **draw), miss_point(a, b, **draw))

    def test_unsupported_input_is_refused_or_counted(self):
        class Custom(Battlefield):
            pass

        def custom():
            w = check.SCENES["area_instant"].build(1)
            w.battlefield = Custom(w.systems.settings["battlefield"])
            return w

        def huge():
            w = check.SCENES["same_tick"].build(1)
            for u in w.units.values():
                u.hp = 1 << 60
            return w

        for build, reason in ((custom, "custom_battlefield"), (huge, "number_range")):
            with self.subTest(reason):
                reference = build()
                w = build()
                with use_combat(self.kernel), self.assertRaises(UnsupportedCombat) as caught:
                    for _ in range(40):
                        w.step()
                self.assertEqual(caught.exception.reason, reason)
                w = build()
                with use_combat(LIBRARY, fallback=True) as kernel:
                    for _ in range(12):
                        if w.outcome is None:
                            w.step()
                for _ in range(12):
                    if reference.outcome is None:
                        reference.step()
                self.assertEqual(repr(w.events), repr(reference.events))
                self.assertGreater(kernel.fallbacks[reason], 0)
        self.assertEqual(self.kernel.fallbacks, {})

    def test_a_method_replaced_on_the_instance_is_never_bypassed(self):
        """The way observers used to listen. The kernel would not call them, so it steps aside."""
        def listen(module, name, seen):
            original = getattr(module, name)
            setattr(module, name, lambda *args, **options: seen.append(name) or original(*args, **options))

        for scene, part, name in (("area_instant", "battlefield", "splash"), ("area_missiles", "projectiles", "_impact")):
            worlds, heard = [check.SCENES[scene].build(3) for _ in range(3)], ([], [], [])
            for w, seen in zip(worlds, heard):
                listen(getattr(w.systems, part), name, seen)
            plain, strict, falling = worlds
            with self.subTest(name):
                with use_combat(self.kernel), self.assertRaises(UnsupportedCombat) as caught:
                    for _ in range(40):
                        strict.step()
                self.assertEqual(caught.exception.reason, "patched_" + part)
                with use_combat(LIBRARY, fallback=True) as kernel:
                    for _ in range(40):
                        falling.step()
                for _ in range(40):
                    plain.step()
                self.assertGreater(len(heard[0]), 0)
                self.assertEqual(heard[2], heard[0])
                self.assertEqual((falling.checksum(), falling.events), (plain.checksum(), plain.events))
                self.assertGreater(kernel.fallbacks["patched_" + part], 0)
                self.assertEqual(kernel.calls["settle"], 0)

    def test_native_error_is_never_a_fallback(self):
        w = check.SCENES["same_tick"].build(1)
        with use_combat(LIBRARY, fallback=True) as kernel:
            kernel._fn = dict(kernel._fn, settle=lambda *args: -1)
            with self.assertRaisesRegex(RuntimeError, "settle failed"):
                w.step()
        self.assertEqual(kernel.fallbacks, {})
        self.assertEqual({u.hp for u in w.units.values()}, {20, 30})
        self.assertFalse([e for e in w.events if e["event"] == "damage"])

    def test_small_output_buffer_is_retried(self):
        w = check.SCENES["area_missiles"].build(2)
        x = w.fork()
        settle = self.kernel._settle
        with use_combat(self.kernel), patch.object(native.CombatKernel, "_settle",
                                                   lambda _, a, b, n: settle(a, b, 1)):
            for _ in range(20):
                w.step()
        for _ in range(20):
            x.step()
        self.assertEqual(repr(w.events), repr(x.events))

    def test_context_is_scoped_and_waiting_missiles_need_no_call(self):
        w = check.SCENES["area_missiles"].build(1)
        with use_combat(LIBRARY) as kernel:
            self.assertIs(current(), kernel)
            self.assertIsNone(Context().run(current))
            self.assertEqual(sum(kernel.calls.values()), 0)      # the self-check does not count
            while not w.shots:
                w.step()
            self.assertEqual((kernel.calls["settle"], kernel.work["idle"]), (0, 1))
            with self.assertRaises(ValueError), use_combat(kernel, fallback=True):
                pass
        self.assertIsNone(current())


if __name__ == "__main__":
    unittest.main()
