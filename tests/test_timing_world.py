"""Black-box cross-unit verification of World(..., systems={'timing': {}})."""
from __future__ import annotations

from fractions import Fraction
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.model import SystemsView, View
from sim.weapon_timing import assess, deadlines


def _rules(overrides=None):
    data = Rules.load().export()
    for name, patch in (overrides or {}).items():
        data["types"][name].update(patch)
    return Rules.from_dict(data)


def _world(*, hz=4, seed=0, systems=None, rules=None, slots=None):
    slots = slots or [Slot(1), Slot(2), Slot(3)]
    return World(Grid.plain(48, 28, water_y=16), slots, rules=rules or Rules.load(),
                 seed=seed, hz=hz, limit_s=300, systems=systems)


def _step(w, n):
    for _ in range(n):
        w.step()


def _ok(w, intents):
    receipts = w.issue(intents)
    bad = [r for r in receipts if r[2]]
    if bad:
        raise AssertionError(f"unexpected order rejection: {bad}")
    return receipts


def _spawn_quad(w):
    """Spawn melee, ranged, ship and building attackers against stationary high-HP targets."""
    tc, house = w.spawn(2, "town_center", (14, 8)), w.spawn(2, "house", (10, 8))
    dock = w.spawn(2, "dock", (15.5, 21.5))      # unarmed (garrison=0), 1800 HP
    melee, ranged = w.spawn(1, "knight", (11.5, 8.0)), w.spawn(1, "archer", (12.0, 12.0))
    ship, tower = w.spawn(3, "galley", (11.0, 21.5)), w.spawn(3, "tower", (19, 8))
    _ok(w, {
        1: [Order(melee, "attack", w.contact_id(1, tc)), Order(ranged, "attack", w.contact_id(1, tc))],
        3: [Order(ship, "attack", w.contact_id(3, dock)), Order(tower, "attack", w.contact_id(3, tc))],
    })
    return dict(melee=melee, ranged=ranged, ship=ship, tower=tower, tc=tc, house=house, dock=dock)


class TimingWorldTests(unittest.TestCase):
    def test_first_strike_and_sustained_4_10_20_hz_across_archetypes(self):
        for hz in (4, 10, 20):
            with self.subTest(reference_hz=hz):
                w = _world(hz=hz, systems={"timing": {}})
                ids = _spawn_quad(w)
                self.assertIs(type(w.observe(1)), SystemsView)
                self.assertEqual(w.observe(1).modules, ("timing",))
                _step(w, 16 * hz)
                rep = assess(w.events, hz)
                for key in ("melee", "ranged", "ship", "tower"):
                    uid, spec = ids[key], w.spec(w.units[ids[key]])
                    info, first = rep["shooters"][uid], 1 + w.ticks(spec.windup)
                    self.assertEqual(info["first_tick"], first, key)
                    self.assertGreaterEqual(info["fires"], 5, key)
                    self.assertEqual(info["fire_ticks"],
                                     deadlines(first, max(spec.reload, spec.windup), hz, info["fires"]), key)
                self.assertTrue(w.units[ids["tc"]].hp > 0 and w.units[ids["dock"]].hp > 0)
                self.assertEqual({r[0] for r in w.systems.timing.state()},
                                 {ids["melee"], ids["ranged"], ids["ship"], ids["tower"]})

        # 1.83s * {4, 10, 20} Hz = {7.32, 18.3, 36.6} ticks: fractional at all three rates.
        frac = _rules({
            "knight": {"reload": 1.83, "windup": 0.4},
            "archer": {"reload": 1.83, "windup": 0.35, "accuracy": 1.0},
            "galley": {"reload": 1.83, "windup": 0.25, "accuracy": 1.0},
            "tower": {"reload": 1.83, "windup": 0.2, "accuracy": 1.0},
            "town_center": {"hp": 10000}, "dock": {"hp": 10000},
        })
        for hz in (4, 10, 20):
            with self.subTest(fractional_hz=hz):
                timed, legacy = _world(hz=hz, systems={"timing": {}}, rules=frac), _world(hz=hz, rules=frac)
                t_ids, l_ids = _spawn_quad(timed), _spawn_quad(legacy)
                _step(timed, 18 * hz)
                _step(legacy, 18 * hz)
                t_rep, l_rep = assess(timed.events, hz), assess(legacy.events, hz)
                for key in ("melee", "ranged", "ship", "tower"):
                    ti, li = t_rep["shooters"][t_ids[key]], l_rep["shooters"][l_ids[key]]
                    self.assertGreaterEqual(ti["fires"], 9, key)
                    self.assertEqual(ti["fire_ticks"], deadlines(ti["first_tick"], 1.83, hz, ti["fires"]), key)
                    n = min(ti["fires"], li["fires"])
                    self.assertGreater(li["fire_ticks"][n - 1], ti["fire_ticks"][n - 1], key)

    def test_reissue_same_command_and_rejected_orders_do_not_reset(self):
        base, spam = _world(systems={"timing": {}}), _world(systems={"timing": {}})
        b_ids, s_ids = _spawn_quad(base), _spawn_quad(spam)
        tc1, dock3, tc3 = (spam.contact_id(1, s_ids["tc"]),
                           spam.contact_id(3, s_ids["dock"]), spam.contact_id(3, s_ids["tc"]))
        for i in range(44):
            base.step()
            _ok(spam, {
                1: [Order(s_ids["melee"], "attack", tc1), Order(s_ids["ranged"], "attack", tc1)],
                3: [Order(s_ids["ship"], "attack", dock3), Order(s_ids["tower"], "attack", tc3)],
            })
            if i in (1, 5, 10):
                rej = spam.issue({
                    1: [Order(s_ids["melee"], "attack", 99999)],
                    3: [Order(s_ids["tower"], "move", point=(20.0, 8.0)),
                        Order(s_ids["ship"], "idle"), Order(s_ids["ship"], "guard")],
                })
                self.assertTrue(all(reason for _, _, reason in rej))
            spam.step()
        b_rep, s_rep = assess(base.events, 4), assess(spam.events, 4)
        for key in ("melee", "ranged", "ship", "tower"):
            self.assertEqual(s_rep["shooters"][s_ids[key]]["fire_ticks"],
                             b_rep["shooters"][b_ids[key]]["fire_ticks"], key)
        self.assertEqual(spam.systems.timing.state(), base.systems.timing.state())

    def test_switch_target_or_abort_cannot_bypass_reload_and_stays_isolated(self):
        cases = (
            ("switch_early", 0, "house", 11),
            ("switch_late", 7, "house", 13),
            ("abort_same_tick", 0, "tc", 11),
            ("abort_delayed", 7, "tc", 13),
            ("move_abort", 1, "tc", 11),
        )
        for mode, wait, tgt_key, want_t2 in cases:
            with self.subTest(mode=mode):
                w = _world(systems={"timing": {}})
                ids = _spawn_quad(w)
                a = ids["melee"]
                _step(w, 3)  # knight fires at tick 3 (W=2), ready=11
                first_ready = w.units[a].ready
                self.assertEqual(first_ready, 11)
                if mode.startswith("switch"):
                    _step(w, wait)
                elif mode == "move_abort":
                    _ok(w, {1: [Order(a, "move", point=(11.3, 8.0))]})
                    w.step()
                else:
                    _ok(w, {1: [Order(a, "idle")]})
                    _step(w, wait)
                _ok(w, {1: [Order(a, "attack", w.contact_id(1, ids[tgt_key]))]})
                _step(w, 45 - w.tick)
                af = [(e["tick"], e["target"]) for e in w.events if e["event"] == "fire" and e["actor"] == a]
                self.assertEqual(af[:2], [(3, ids["tc"]), (want_t2, ids[tgt_key])])
                self.assertGreaterEqual(af[1][0], first_ready)
                if want_t2 > first_ready:
                    tail = tuple(t for t, _ in af[1:])
                    self.assertEqual(tail, deadlines(want_t2, 1.8, 4, len(tail)))
                rep = assess(w.events, 4)
                for key in ("ranged", "ship", "tower"):
                    uid, spec = ids[key], w.spec(w.units[ids[key]])
                    info = rep["shooters"][uid]
                    self.assertEqual(info["fire_ticks"],
                                     deadlines(1 + w.ticks(spec.windup), spec.reload, 4, info["fires"]), key)

        # Cross-archetype windup cancel, ship abort/reissue, and building target switch.
        w = _world(systems={"timing": {}})
        ids = _spawn_quad(w)
        w.step()  # tick 1: galley & tower fired (ready 13, 9); knight & archer in windup
        _ok(w, {1: [Order(ids["melee"], "idle")],
                3: [Order(ids["ship"], "idle"), Order(ids["tower"], "attack", w.contact_id(3, ids["house"]))]})
        _ok(w, {1: [Order(ids["melee"], "attack", w.contact_id(1, ids["tc"]))],
                3: [Order(ids["ship"], "attack", w.contact_id(3, ids["dock"]))]})
        _step(w, 14)
        rep = assess(w.events, 4)
        self.assertEqual(rep["shooters"][ids["melee"]]["first_tick"], 4)
        self.assertEqual(rep["shooters"][ids["ranged"]]["first_tick"], 3)
        self.assertEqual(rep["shooters"][ids["ship"]]["fire_ticks"][:2], (1, 13))
        tf = [(e["tick"], e["target"]) for e in w.events if e["event"] == "fire" and e["actor"] == ids["tower"]]
        self.assertEqual(tf[:2], [(1, ids["tc"]), (9, ids["house"])])

    def test_snapshot_fork_recovery_and_replay_determinism(self):
        w = _world(seed=7, systems={"timing": {}})
        ids = _spawn_quad(w)
        _step(w, 13)  # past knight shot 2 (tick 11) -> fractional anchor 51/5
        row = next(r for r in w.systems.timing.state() if r[0] == ids["melee"])
        self.assertGreater(Fraction(row[1]).denominator, 1)

        snap = w.snapshot()
        snap_sum, fork_same, fork_alt = snap.checksum(), w.fork(snap), w.fork()
        self.assertEqual((fork_same.checksum(), fork_alt.checksum()), (snap_sum, snap_sum))

        _ok(fork_alt, {1: [Order(ids["melee"], "idle")]})
        fork_alt.kill(fork_alt.units[ids["ship"]], ids["dock"])
        self.assertNotIn(ids["ship"], {r[0] for r in fork_alt.systems.timing.state()})
        _step(fork_alt, 10)
        _ok(fork_alt, {1: [Order(ids["melee"], "attack", fork_alt.contact_id(1, ids["tc"]))]})
        _step(fork_alt, 25)
        self.assertEqual(snap.checksum(), snap_sum)
        self.assertNotEqual(fork_alt.checksum(), w.checksum())

        _step(w, 35)
        _step(fork_same, 35)
        self.assertEqual((w.checksum(), w.events), (fork_same.checksum(), fork_same.events))
        mi = assess(w.events, 4)["shooters"][ids["melee"]]
        self.assertEqual(mi["fire_ticks"], deadlines(3, 1.8, 4, mi["fires"]))

        replay = _world(seed=7, systems={"timing": {}})
        _spawn_quad(replay)
        _step(replay, 48)
        self.assertEqual((replay.checksum(), replay.events), (w.checksum(), w.events))

    def test_edge_degradation_failure_cases_and_default_compatibility(self):
        for bad in ({"timing": {"extra": 1}}, {"timing": "on"}, {"timing": []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _world(systems=bad)
        self.assertEqual(_world(systems={"timing": None}).systems.timing.state(),
                         _world(systems={"timing": {}}).systems.timing.state())

        leg_a, leg_b = _world(seed=5, systems=None), _world(seed=5, systems={})
        _spawn_quad(leg_a)
        _spawn_quad(leg_b)
        _step(leg_a, 24)
        _step(leg_b, 24)
        self.assertIsNone(leg_a.systems)
        self.assertIs(type(leg_a.observe(1)), View)
        self.assertEqual((leg_a.checksum(), leg_a.events), (leg_b.checksum(), leg_b.events))
        self.assertEqual({k: v.getstate() for k, v in leg_a.streams.items()},
                         {k: v.getstate() for k, v in leg_b.streams.items()})

        rules = _rules({
            "knight": {"reload": 0.1, "windup": 0.0, "accuracy": 1.0},
            "archer": {"reload": 0.4, "windup": 0.7, "accuracy": 1.0},
            "town_center": {"hp": 10000},
        })
        slots = [Slot(1, team=1), Slot(2, team=2), Slot(3, team=1), Slot(4, team=1)]
        w = _world(hz=4, systems={"timing": {}}, rules=rules, slots=slots)
        tc_t = w.spawn(2, "town_center", (14, 8))
        uncrewed, near_tower = w.spawn(4, "town_center", (20, 8)), w.spawn(4, "tower", (14, 11))
        fast, slow_w = w.spawn(1, "knight", (11.5, 8.0)), w.spawn(3, "archer", (14.0, 14.0))
        _ok(w, {1: [Order(fast, "attack", w.contact_id(1, tc_t))],
                3: [Order(slow_w, "attack", w.contact_id(3, tc_t))]})
        _step(w, 18)
        rep = assess(w.events, 4)
        self.assertEqual(rep["shooters"][fast]["fire_ticks"], tuple(range(1, 19)))
        self.assertEqual(rep["shooters"][slow_w]["fire_ticks"], deadlines(4, 0.7, 4, 6))
        self.assertNotIn(uncrewed, rep["shooters"])
        self.assertNotIn(near_tower, rep["shooters"])
        self.assertEqual({r[0] for r in w.systems.timing.state()}, {fast, slow_w})
        self.assertEqual(w.streams, {})


if __name__ == "__main__":
    unittest.main()
