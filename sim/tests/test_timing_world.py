"""Black-box World checks for the optional ``timing`` system: first shot, sustained
cadence against ``weapon_timing.deadlines``, re-issue, retarget, stop and fork."""
from __future__ import annotations

import unittest
from fractions import Fraction
from math import ceil

from sim import Grid, Order, Rules, Slot, World
from sim.weapon_timing import deadlines

_TARGET = dict(hp=10**6, speed=0.0, sight=30.0, radius=0.25, attack=0, reach=0.0, reload=1.0)
# name -> (spec, attacker position, target kind, target position). Targets never move.
KINDS = {
    "melee": (dict(speed=1.0, radius=0.25, reach=0.5, reload=2.03, windup=0.0), (5.0, 5.0), "post", (5.8, 5.0)),
    "archer": (dict(speed=1.0, radius=0.25, reach=6.0, reload=1.7, windup=0.35, projectile=7.0),
               (5.0, 10.0), "post", (9.0, 10.0)),
    "tower": (dict(speed=0.0, footprint=2, reach=7.0, reload=2.1, windup=0.5, projectile=7.0),
              (16.0, 6.0), "post", (20.0, 6.5)),
    "galley": (dict(speed=1.0, radius=0.4, medium="water", reach=6.0, reload=3.07, windup=0.2,
                    projectile=7.0), (5.0, 25.0), "buoy", (9.0, 25.0)),
}


def _rules(**over):
    types = {"post": dict(_TARGET), "buoy": dict(_TARGET, medium="water")}
    for name, (spec, *_rest) in KINDS.items():
        types[name] = dict(hp=500, sight=30.0, attack=3, minimum=0.0, accuracy=1.0, shots=1,
                           **{**spec, **over.get(name, {})})
    return Rules.from_dict({"schema": "sim.rules.v1", "label": "timing-world-check",
                            "types": types, "techs": {}})


def _world(hz, *, seats=2, timing=True, kinds=tuple(KINDS), over=None):
    """Attackers rotate over every seat but the last, which owns the targets."""
    w = World(Grid.plain(40, 30, water_y=20), [Slot(i) for i in range(1, seats + 1)],
              rules=_rules(**(over or {})), hz=hz, limit_s=600,
              systems={"timing": {}} if timing else None)
    pairs = {}
    for i, name in enumerate(kinds):
        _spec, pos, target_kind, target_pos = KINDS[name]
        owner = 1 + i % (seats - 1)
        pairs[name] = (w.spawn(owner, name, pos), w.spawn(seats, target_kind, target_pos), owner)
    return w, pairs


def _attack(w, pairs, names=None):
    intents = {}
    for name in names or pairs:
        a, b, owner = pairs[name]
        intents.setdefault(owner, []).append(Order(a, "attack", w.contact_id(owner, b)))
    receipts = w.issue(intents)
    assert not any(why for *_, why in receipts), receipts


def _fires(w, uid):
    return [e["tick"] for e in w.events if e["event"] == "fire" and e["actor"] == uid]


def _ticks(seconds, hz):
    return ceil(Fraction(str(seconds)) * hz)


def _period(name):
    spec = KINDS[name][0]
    return max(spec["reload"], spec["windup"])


class TimingWorldTests(unittest.TestCase):
    def test_first_shot_and_sustained_fire_match_deadlines(self):
        for seats in (2, 3):
            for hz in (4, 10, 20):
                w, pairs = _world(hz, seats=seats)
                _attack(w, pairs)
                for _ in range(15 * hz):
                    w.step()
                for name, (a, b, _owner) in pairs.items():
                    with self.subTest(seats=seats, hz=hz, kind=name):
                        got = _fires(w, a)
                        first = 1 + _ticks(KINDS[name][0]["windup"], hz)
                        self.assertGreaterEqual(len(got), 4)
                        self.assertEqual(got, list(deadlines(first, _period(name), hz, len(got))))
                        self.assertEqual(w.units[a].pos, KINDS[name][1])
                        self.assertEqual(w.units[b].pos, KINDS[name][3])

    def test_legacy_engine_still_rounds_each_reload_up(self):
        w, pairs = _world(4, timing=False, kinds=("melee",))
        _attack(w, pairs)
        for _ in range(40):
            w.step()
        got = _fires(w, pairs["melee"][0])
        self.assertEqual([b - a for a, b in zip(got, got[1:])], [9] * (len(got) - 1))
        self.assertIsNone(w.systems)

    def test_reissuing_the_same_command_never_resets(self):
        for hz in (4, 20):
            base, pairs = _world(hz)
            _attack(base, pairs)
            spam, spam_pairs = _world(hz)
            for _ in range(10 * hz):
                base.step()
                _attack(spam, spam_pairs)
                spam.step()
            for name in pairs:
                with self.subTest(hz=hz, kind=name):
                    self.assertEqual(_fires(spam, spam_pairs[name][0]), _fires(base, pairs[name][0]))

    def test_retarget_or_stop_cannot_skip_reload(self):
        hz = 10
        for mode in ("retarget", "stop", "stop_then_attack"):
            w, pairs = _world(hz)
            w.spawn(len(w.players), "post", (5.0, 5.8))  # second melee target, also in reach
            _attack(w, pairs)
            a, b, owner = pairs["melee"]
            other = next(u for u in w.units.values() if u.pos == (5.0, 5.8))
            while not _fires(w, a):
                w.step()
            shot = _fires(w, a)[0]
            intents = {"retarget": [Order(a, "attack", w.contact_id(owner, other.id))],
                       "stop": [Order(a, "idle")], "stop_then_attack": [Order(a, "idle")]}[mode]
            w.issue({owner: intents})
            w.step()
            if mode == "stop_then_attack":
                _attack(w, pairs, ["melee"])
            for _ in range(8 * hz):
                w.step()
            with self.subTest(mode=mode):
                later = [t for t in _fires(w, a) if t > shot]
                ready = shot + _ticks(KINDS["melee"][0]["reload"], hz)
                if mode == "stop":
                    self.assertEqual(later, [])
                else:
                    self.assertEqual(later[0], ready)
                # Every other attacker keeps its own undisturbed schedule.
                for name, (x, _t, _o) in pairs.items():
                    if name != "melee":
                        got = _fires(w, x)
                        first = 1 + _ticks(KINDS[name][0]["windup"], hz)
                        self.assertEqual(got, list(deadlines(first, _period(name), hz, len(got))))

    def test_windup_is_paid_again_on_retarget_after_reload(self):
        hz = 4
        w, pairs = _world(hz, kinds=("archer",))
        a, b, owner = pairs["archer"]
        extra = w.spawn(len(w.players), "post", (9.0, 11.0))
        _attack(w, pairs)
        for _ in range(20):
            w.step()
        w.issue({owner: [Order(a, "attack", w.contact_id(owner, extra))]})
        switch = w.tick + 1
        for _ in range(20):
            w.step()
        later = [t for t in _fires(w, a) if t >= switch]
        spec = KINDS["archer"][0]
        prior = max(t for t in _fires(w, a) if t < switch)
        self.assertEqual(later[0], max(switch + _ticks(spec["windup"], hz), prior + _ticks(spec["reload"], hz)))

    def test_fork_branches_replay_and_stay_independent(self):
        hz = 10
        w, pairs = _world(hz)
        _attack(w, pairs)
        for _ in range(37):
            w.step()
        snap = w.snapshot()
        branch, cancelled = w.fork(snap), w.fork(snap)
        a = pairs["archer"][0]
        cancelled.issue({pairs["archer"][2]: [Order(a, "idle")]})
        for _ in range(60):
            w.step()
            branch.step()
            cancelled.step()
        self.assertEqual(branch.checksum(), w.checksum())
        self.assertEqual(branch.events, w.events)
        self.assertEqual(branch.systems.timing.state(), w.systems.timing.state())
        self.assertEqual(max(_fires(cancelled, a)), max(t for t in _fires(w, a) if t <= 37))
        for name in ("melee", "tower", "galley"):
            self.assertEqual(_fires(cancelled, pairs[name][0]), _fires(w, pairs[name][0]))

    def test_degenerate_inputs(self):
        for bad in ({"x": 1}, 5, [], "timing"):
            with self.assertRaises((TypeError, ValueError)):
                World(Grid.plain(8, 8), [Slot(1), Slot(2)], rules=_rules(), systems={"timing": bad})
        with self.assertRaises(ValueError):  # zero reload is refused by the rules
            _rules(melee={"reload": 0.0})
        # A reload under one tick saturates at one shot per tick, never more.
        w, pairs = _world(4, kinds=("melee",), over={"melee": {"reload": 0.1}})
        _attack(w, pairs)
        for _ in range(12):
            w.step()
        self.assertEqual(_fires(w, pairs["melee"][0]), list(range(1, 13)))
        # Out of reach: no shot and no clock entry; removal clears the unit's timeline.
        w, pairs = _world(4, kinds=("archer", "melee"), over={"archer": {"reach": 1.0, "speed": 0.0}})
        _attack(w, pairs)
        for _ in range(12):
            w.step()
        archer, melee = pairs["archer"][0], pairs["melee"][0]
        self.assertEqual(_fires(w, archer), [])
        self.assertEqual([row[0] for row in w.systems.timing.state()], [melee])
        w.kill(w.units[melee], 0)
        self.assertEqual(w.systems.timing.state(), [])


if __name__ == "__main__":
    unittest.main()
