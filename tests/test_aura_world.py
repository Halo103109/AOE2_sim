"""Black-box World tests for auras with timing, projectiles, techs, diplomacy and regen."""
from __future__ import annotations

from math import hypot
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit

RICH = (2000, 2000, 2000, 2000)
_DATA = Rules.load(Path(__file__).resolve().parents[1] / "standard.json").export()
_DATA["types"]["archer"]["accuracy"] = 1.0
RULES = Rules.from_dict(_DATA)


def _world(effects, *, slots=None, hz=4, extra=None, seed=0):
    slots = slots or [Slot(2, 10, stock=RICH, age=3), Slot(5, 20, stock=RICH, age=3)]
    systems = {"auras": {"effects": effects}, "timing": {}, "projectiles": {}, **(extra or {})}
    return World(Grid.plain(48, 36), slots, rules=RULES, seed=seed, hz=hz, systems=systems)


def _one(w, owner, order):
    (_, _, reason), = w.issue({owner: [order]})
    return reason


def _events(w, kind, actor=None):
    return [e for e in w.events if e["event"] == kind and (actor is None or e["actor"] == actor)]


def _until(w, pred):
    while not pred():
        w.step()


def _pact(w, a, ua, b, ub, name="alliance"):
    assert _one(w, a, Order(ua, "offer_" + name, b)) == ""
    w.step()
    assert _one(w, b, Order(ub, "accept_" + name, a)) == ""
    w.step()


class AuraWorldTests(unittest.TestCase):
    def test_boundary_exit_entry_speed_and_partial_same_kind(self):
        fx = [{"name": "haste", "source": "knight", "targets": ["archer"], "radius": 2.0, "speed": 2.0}]
        w = _world(fx, hz=4)
        w.spawn(2, "knight", (10.0, 10.0))
        inside = w.spawn(2, "archer", (11.6, 10.0))   # dist 1.6 -> exits on tick 1
        edge = w.spawn(2, "archer", (10.0, 12.0))     # dist 2.0 exact boundary -> exits on tick 1
        out = w.spawn(2, "archer", (10.0, 7.99))      # dist 2.01 -> outside
        enter = w.spawn(2, "archer", (7.8, 10.0))     # dist 2.2 -> enters on tick 1
        w.issue({2: [Order(inside, "move", point=(25.0, 10.0)), Order(edge, "move", point=(10.0, 25.0)),
                     Order(out, "move", point=(10.0, 1.0)), Order(enter, "move", point=(10.0, 10.0))]})
        for expect in ((12.08, 12.48, 7.75, 8.04), (12.32, 12.72, 7.51, 8.52)):
            w.step()
            got = (w.units[inside].x, w.units[edge].y, w.units[out].y, w.units[enter].x)
            for a, b in zip(got, expect):
                self.assertAlmostEqual(a, b)
        self.assertAlmostEqual(w.players[2].types["archer"].speed, 0.96)

    def test_partial_same_kind_damage_and_fractional_timing_reload(self):
        fx = [{"name": "volley", "source": "monk", "targets": ["archer"],
               "radius": 2.0, "attack": 4.0, "reload": 0.6}]
        w = _world(fx, hz=4)
        w.spawn(2, "monk", (10.0, 10.0))
        buffed, plain = w.spawn(2, "archer", (11.0, 10.0)), w.spawn(2, "archer", (11.0, 22.0))
        t1, t2 = w.spawn(5, "knight", (14.5, 10.0)), w.spawn(5, "knight", (14.5, 22.0))
        w.issue({2: [Order(buffed, "attack", w.contact_id(2, t1)),
                     Order(plain, "attack", w.contact_id(2, t2))]})
        for _ in range(30):
            w.step()
        # Buffed: reload 2.0*0.6 = 1.2s = 4.8 ticks -> fractional cadence [3, 8, 13, 18, 23, 27].
        self.assertEqual([e["tick"] for e in _events(w, "fire", buffed)], [3, 8, 13, 18, 23, 27])
        self.assertEqual([e["tick"] for e in _events(w, "fire", plain)], [3, 11, 19, 27])
        self.assertEqual((w.units[t1].hp, w.units[t2].hp), (64, 92))  # 6*6=36 vs 4*2=8 damage
        self.assertEqual(w.players[2].types["archer"].attack, 4)

    def test_in_flight_projectile_frozen_across_caster_death_and_leaving_aura(self):
        fx = [{"name": "fury", "source": "monk", "targets": ["archer"],
               "radius": 2.0, "attack": 6.0, "reload": 0.5}]
        slots = [Slot(2, 10, stock=RICH, age=3), Slot(5, 20, stock=RICH, age=3), Slot(9, 30, age=3)]
        base = _world(fx, slots=slots, hz=8)
        caster = base.spawn(2, "monk", (10.0, 10.0), hp=4)
        archer, target = base.spawn(2, "archer", (11.8, 10.0)), base.spawn(5, "knight", (16.0, 10.0))
        slayer = base.spawn(5, "militia", (10.0, 10.7))
        self.assertEqual(_one(base, 2, Order(archer, "attack", base.contact_id(2, target))), "")
        # Caster killed during windup (before launch) -> unboosted damage (4-2 = 2).
        pre = base.fork()
        self.assertEqual(_one(pre, 5, Order(slayer, "attack", pre.contact_id(5, caster))), "")
        _until(pre, lambda: _events(pre, "damage", archer))
        self.assertNotIn(caster, pre.units)
        self.assertEqual(pre.units[target].hp, 98)

        _until(base, lambda: _events(base, "fire", archer))
        self.assertEqual((len(base.shots), base.units[target].hp), (1, 100))

        # Branch A: caster killed mid-flight -> shot 1 keeps frozen 8 dmg; shot 2 reverts to 2 & base reload.
        dead_w = base.fork()
        self.assertEqual(_one(dead_w, 5, Order(slayer, "attack", dead_w.contact_id(5, caster))), "")
        dead_w.step()
        self.assertEqual((len(dead_w.shots), caster in dead_w.units), (1, False))
        _until(dead_w, lambda: len(_events(dead_w, "damage", archer)) >= 1)
        self.assertEqual(dead_w.units[target].hp, 92)
        _until(dead_w, lambda: len(_events(dead_w, "fire", archer)) >= 3)
        fires = [e["tick"] for e in _events(dead_w, "fire", archer)]
        self.assertEqual((dead_w.units[target].hp, fires[2] - fires[1]), (90, 16))

        # Branch B: archer leaves aura mid-flight -> shot 1 still hits for 8, next shot for 2.
        leave_w = base.fork()
        self.assertEqual(_one(leave_w, 2, Order(archer, "move", point=(13.0, 10.0))), "")
        _until(leave_w, lambda: _events(leave_w, "damage", archer))
        self.assertGreater(hypot(leave_w.units[archer].x - 10.0, leave_w.units[archer].y - 10.0), 2.0)
        self.assertEqual(leave_w.units[target].hp, 92)
        self.assertEqual(_one(leave_w, 2, Order(archer, "attack", leave_w.contact_id(2, target))), "")
        _until(leave_w, lambda: len(_events(leave_w, "damage", archer)) >= 2)
        self.assertEqual(leave_w.units[target].hp, 90)

        # Branch C: incidental interception after caster death also uses frozen launch spec.
        stray_w = base.fork()
        self.assertEqual(_one(stray_w, 5, Order(slayer, "attack", stray_w.contact_id(5, caster))), "")
        stray_w.step()
        bystander = stray_w.spawn(9, "militia", (14.5, 10.0))
        _until(stray_w, lambda: _events(stray_w, "impact", archer))
        self.assertEqual(stray_w.units[bystander].hp, 31)  # 40 - (10 - 1)

    def test_tech_gate_stacking_and_unit_conversion(self):
        fx = [
            {"name": "fletch", "source": "knight", "targets": ["archer"], "radius": 4.0, "attack": 3.0,
             "tech": "fletching"},
            {"name": "march", "source": "monk", "targets": ["militia"], "radius": 4.0, "speed": 2.0},
            {"name": "might", "source": "monk", "targets": ["swordsman"], "radius": 4.0, "attack": 4.0},
        ]
        w = _world(fx, hz=4)
        smith, rax = w.spawn(2, "smith", (4.5, 4.5)), w.spawn(2, "barracks", (4.5, 10.5))
        w.spawn(2, "knight", (14.0, 10.0))
        a_in, a_out = w.spawn(2, "archer", (15.0, 10.0)), w.spawn(2, "archer", (15.0, 22.0))
        t_in, t_out = w.spawn(5, "knight", (18.5, 10.0)), w.spawn(5, "knight", (18.5, 22.0))
        w.spawn(2, "monk", (28.0, 10.0))
        foot = w.spawn(2, "militia", (29.0, 10.0))
        w.issue({2: [Order(a_in, "attack", w.contact_id(2, t_in)),
                     Order(a_out, "attack", w.contact_id(2, t_out)),
                     Order(foot, "move", point=(31.0, 10.0))]})
        w.step()
        self.assertAlmostEqual(w.units[foot].x, 29.45)  # militia speed 0.9*2/4
        _until(w, lambda: len(_events(w, "damage", a_in)) >= 1)
        self.assertEqual((w.units[t_in].hp, w.units[t_out].hp), (98, 98))  # tech-gated aura off

        w.issue({2: [Order(a_in, "idle"), Order(a_out, "idle"), Order(foot, "idle"),
                     Order(smith, "research", item="fletching"),
                     Order(rax, "research", item="weapons_drill")]})
        _until(w, lambda: len(_events(w, "researched")) >= 2)
        self.assertEqual(w.units[foot].kind, "swordsman")
        hp_in, hp_out, x0 = w.units[t_in].hp, w.units[t_out].hp, w.units[foot].x
        w.issue({2: [Order(a_in, "attack", w.contact_id(2, t_in)),
                     Order(a_out, "attack", w.contact_id(2, t_out)),
                     Order(foot, "move", point=(32.0, 10.0))]})
        w.step()
        self.assertAlmostEqual(w.units[foot].x - x0, 0.225)  # lost militia speed aura
        foe = w.spawn(5, "knight", (w.units[foot].x + 0.7, 10.0))
        self.assertEqual(_one(w, 2, Order(foot, "attack", w.contact_id(2, foe))), "")
        _until(w, lambda: len(_events(w, "damage", a_in)) >= 2 and _events(w, "damage", foot))
        # a_in: +1 tech +3 aura = 6 dmg; a_out: +1 tech = 3 dmg; swordsman: 7 +4 aura -2 = 9 dmg.
        self.assertEqual((hp_in - w.units[t_in].hp, hp_out - w.units[t_out].hp), (6, 3))
        self.assertEqual(_events(w, "damage", foot)[0]["damage"], 9)
        audit(w)

    def test_diplomacy_changes_allies_truce_and_enemy_auras(self):
        fx = [
            {"name": "rally", "source": "monk", "targets": ["archer"], "radius": 4.0,
             "relation": "allies", "speed": 1.5, "regen": 4.0},
            {"name": "hex", "source": "monk", "targets": ["archer"], "radius": 4.0,
             "relation": "enemy", "speed": 0.5, "attack": -10.0},
        ]
        slots = [Slot(2, 10, stock=RICH, age=3), Slot(5, 10, age=3), Slot(9, 20, age=3), Slot(14, age=3)]
        w = _world(fx, slots=slots, hz=4, extra={"relations": {"locked_teams": False, "truce_s": 30}})
        monk = w.spawn(2, "monk", (10.0, 10.0))
        ally, foe = w.spawn(5, "archer", (10.0, 12.0), hp=20), w.spawn(9, "archer", (10.0, 8.0), hp=20)
        solo = w.spawn(14, "archer", (12.0, 10.0), hp=20)
        self.assertEqual(_one(w, 14, Order(solo, "attack", w.contact_id(14, monk))), "no_visible_enemy")
        for setup_fn, dest, dx, dhp in (
            (None, (13.5, 10.0), 0.12, 0),                                          # hostile -> hex
            (lambda: _pact(w, 2, monk, 14, solo, "truce"), (13.8, 10.0), 0.24, 0),  # truce -> neither
            (lambda: (_one(w, 2, Order(monk, "break_truce", 14)), w.step(),
                      _pact(w, 2, monk, 14, solo, "alliance")), (13.9, 10.0), 0.36, 1),  # ally -> rally
            (lambda: (_one(w, 2, Order(monk, "break_alliance", 14)), w.step()),
             (13.95, 10.0), 0.12, 0),                                               # broken -> hex again
        ):
            if setup_fn:
                setup_fn()
            x0, hp0 = w.units[solo].x, w.units[solo].hp
            self.assertEqual(_one(w, 14, Order(solo, "move", point=dest)), "")
            w.step()
            self.assertAlmostEqual(w.units[solo].x - x0, dx)
            self.assertEqual(w.units[solo].hp - hp0, dhp)
        self.assertEqual((w.units[ally].hp > 20, w.units[foe].hp), (True, 20))
        audit(w)

    def test_regen_cap_bloodlines_garrison_foundation_replay_and_invalid_configs(self):
        fx = [
            {"name": "mend", "source": "monk", "targets": ["knight"], "radius": 4.0, "regen": 8.0},
            {"name": "keep", "source": "castle", "targets": ["knight"], "radius": 6.0, "speed": 1.5},
        ]
        w = _world(fx, hz=4)
        monk, tower = w.spawn(2, "monk", (10.0, 10.0)), w.spawn(2, "tower", (10.0, 12.0))
        stable = w.spawn(2, "stable", (4.5, 4.5))
        w.spawn(2, "castle", (25.0, 20.0), hp=1, foundation=True)
        k_site, k = w.spawn(2, "knight", (25.0, 23.0)), w.spawn(2, "knight", (11.0, 10.0), hp=99)
        k_dead, foe = w.spawn(2, "knight", (11.5, 10.0), hp=5), w.spawn(5, "pikeman", (12.2, 10.0))
        self.assertEqual(_one(w, 5, Order(foe, "attack", w.contact_id(5, k_dead))), "")
        self.assertEqual(_one(w, 2, Order(k_site, "move", point=(25.0, 28.0))), "")
        w.step()
        self.assertEqual((w.units[k].hp, _events(w, "regen", k)[-1]["amount"]), (100.0, 1.0))
        self.assertAlmostEqual(w.units[k_site].y - 23.0, 1.35 / 4)  # foundation source inactive
        w.step()
        self.assertEqual(len(_events(w, "regen", k)), 1)  # capped at 100
        _until(w, lambda: k_dead not in w.units)
        dead_regens = len(_events(w, "regen", k_dead))
        w.step()
        self.assertEqual(len(_events(w, "regen", k_dead)), dead_regens)  # no revival
        # Garrisoned caster stops healing; bloodlines raises cap to 120; unload resumes regen & fork matches.
        self.assertEqual(_one(w, 2, Order(monk, "board", tower)), "")
        w.step()
        k2 = w.spawn(2, "knight", (11.0, 9.5), hp=95)
        w.step()
        self.assertEqual((w.units[monk].inside, w.units[k2].hp), (tower, 95.0))
        self.assertEqual(_one(w, 2, Order(stable, "research", item="bloodlines")), "")
        _until(w, lambda: _events(w, "researched"))
        self.assertAlmostEqual(w.units[k2].hp, 114.0)  # scaled 95/100 * 120, no regen while garrisoned
        self.assertEqual(_one(w, 2, Order(tower, "unload", point=(10.0, 10.0))), "")
        fork = w.fork()
        for sim_w in (w, fork):
            for _ in range(5):
                sim_w.step()
        self.assertEqual((w.units[k2].hp, w.checksum()), (120.0, fork.checksum()))
        self.assertEqual([e["hp"] for e in _events(w, "regen", k2)], [116.0, 118.0, 120.0])
        audit(w)
        for bad in ({"source": "dragon"}, {"tech": "no"}, {"radius": -1}, {"relation": "enemy", "regen": 2}):
            row = {"name": "x", "source": "monk", "targets": ["archer"], "radius": 2, "speed": 1.2, **bad}
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _world([row])
        plain = lambda s: World(Grid.plain(16, 16), [Slot(1), Slot(2)], rules=RULES, systems=s).checksum()
        self.assertEqual(plain(None), plain({}))


if __name__ == "__main__":
    unittest.main()
