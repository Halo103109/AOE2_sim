"""Unit tests for sim.combat_load deterministic microbenchmark."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import subprocess
import sys
import tracemalloc
import unittest

from sim import Grid, Slot, World
from sim.combat_load import build_world, main, run_load

_DET_KEYS = ("seats", "seed", "units_per_seat", "ticks", "hz", "ticks_run", "checksum",
             "peak_shots", "peak_units", "final_shots", "final_units", "shots_launched",
             "damage_events", "impact_events")


class CombatLoadTests(unittest.TestCase):
    def test_same_seed_repeatable_and_json_dict(self):
        first = run_load(seats=4, seed=17, units_per_seat=6, ticks=24)
        second = run_load(seats=4, seed=17, units_per_seat=6, ticks=24)
        self.assertIs(type(first), dict)
        self.assertEqual(json.loads(json.dumps(first)), first)
        self.assertEqual({k: first[k] for k in _DET_KEYS}, {k: second[k] for k in _DET_KEYS})
        self.assertEqual((first["ticks_run"], first["peak_units"]), (24, 24))
        self.assertGreater(first["shots_launched"], 0)
        self.assertGreater(first["peak_shots"], 0)
        self.assertGreater(first["impact_events"], 0)
        self.assertGreater(first["damage_events"], 0)
        self.assertGreaterEqual(first["elapsed_s"], 0.0)
        self.assertGreaterEqual(first["ticks_per_s"], 0.0)
        self.assertIsNone(first["peak_memory_bytes"])
        self.assertNotEqual(first["checksum"], run_load(seats=4, seed=18, units_per_seat=6, ticks=24)["checksum"])

    def test_all_four_systems_and_seat_range(self):
        world = build_world(seats=3, seed=5, units_per_seat=4, ticks=20)
        self.assertEqual(set(world.systems.modules), {"timing", "projectiles", "auras", "volley"})
        self.assertTrue(world.systems.auras.counts(world))
        for _ in range(20):
            world.step()
        self.assertTrue(world.systems.timing.state())
        self.assertGreater(world.counts["launch"], world.counts["fire"])
        for seats in (2, 5, 8):
            with self.subTest(seats=seats):
                res = run_load(seats=seats, seed=3, units_per_seat=4, ticks=20)
                self.assertEqual((res["seats"], res["peak_units"]), (seats, seats * 4))
                self.assertGreater(res["shots_launched"], 0)
                self.assertGreater(res["peak_shots"], 0)

    def test_memory_and_timing_do_not_affect_world_state(self):
        was_tracing = tracemalloc.is_tracing()
        plain = run_load(seats=3, seed=9, units_per_seat=5, ticks=20, measure_memory=False)
        measured = run_load(seats=3, seed=9, units_per_seat=5, ticks=20, measure_memory=True)
        self.assertEqual(tracemalloc.is_tracing(), was_tracing)
        self.assertEqual({k: plain[k] for k in _DET_KEYS}, {k: measured[k] for k in _DET_KEYS})
        self.assertIsNone(plain["peak_memory_bytes"])
        self.assertIsInstance(measured["peak_memory_bytes"], int)
        self.assertGreaterEqual(measured["peak_memory_bytes"], 0)

    def test_does_not_reset_callers_peak(self):
        from unittest.mock import patch

        if not tracemalloc.is_tracing():
            tracemalloc.start()
            self.addCleanup(tracemalloc.stop)
        with patch.object(tracemalloc, 'reset_peak') as reset:
            r = run_load(seats=2, ticks=0, measure_memory=True)
        reset.assert_not_called()
        self.assertTrue(tracemalloc.is_tracing())
        self.assertEqual(r["memory_scope"], "process")

    def test_boundary_and_degenerate_cases(self):
        zero = run_load(seats=2, seed=0, units_per_seat=3, ticks=0)
        self.assertEqual((zero["ticks_run"], zero["peak_shots"], zero["shots_launched"],
                          zero["damage_events"], zero["ticks_per_s"], zero["peak_units"]), (0, 0, 0, 0, 0.0, 6))
        self.assertEqual(len(zero["checksum"]), 64)
        minimal = run_load(seats=2, seed=1, units_per_seat=1, ticks=20)
        self.assertEqual(minimal["peak_units"], 2)
        self.assertGreater(minimal["shots_launched"], 0)
        self.assertEqual(run_load(seats=2, seed=2, units_per_seat=2, ticks=16)["peak_units"], 4)
        base_a = World(Grid.plain(12, 12), [Slot(1), Slot(2)], seed=4)
        run_load(seats=2, seed=4, units_per_seat=3, ticks=10)
        self.assertEqual(base_a.checksum(), World(Grid.plain(12, 12), [Slot(1), Slot(2)], seed=4).checksum())

    def test_invalid_inputs_rejected(self):
        bad = ({"seats": 1}, {"seats": 9}, {"seats": True}, {"seats": 2.0}, {"seed": -1},
               {"seed": False}, {"units_per_seat": 0}, {"units_per_seat": True}, {"ticks": -1},
               {"ticks": False}, {"hz": 0}, {"hz": True}, {"measure_memory": 1})
        for kwargs in bad:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                run_load(**kwargs)

    def test_cli_outputs_json_and_rejects_bad_args(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["--seats", "3", "--seed", "7", "--units-per-seat", "4", "--ticks", "12"]), 0)
        parsed = json.loads(buf.getvalue())
        direct = run_load(seats=3, seed=7, units_per_seat=4, ticks=12)
        self.assertEqual({k: parsed[k] for k in _DET_KEYS}, {k: direct[k] for k in _DET_KEYS})
        cmd = [sys.executable, "-E", "-S", "-B", "-m", "sim.combat_load"]
        proc = subprocess.run([*cmd, "--seats", "2", "--seed", "5", "--units-per-seat", "4",
                               "--ticks", "10", "--memory"], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIsInstance(json.loads(proc.stdout)["peak_memory_bytes"], int)
        self.assertNotEqual(subprocess.run([*cmd, "--seats", "9"], capture_output=True, check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
