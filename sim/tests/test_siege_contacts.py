"""End-to-end World acceptance tests for optional siege area splash damage.

Uses one shared custom Rules (synthetic test parameters, not real-game data)
to verify mangonel-like, bombard-like, cannon-galleon-like (water/shore), and
upgraded-ram-like (melee) splash behavior through real World events.
"""
from __future__ import annotations

import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.battlefield import Battlefield


def _rules() -> Rules:
    """Shared synthetic Rules for all four siege archetypes (not real-game data)."""
    return Rules.from_dict({
        "schema": "sim.rules.v1",
        "label": "synthetic-siege-splash (test parameters, uncalibrated)",
        "types": {
            "sim_mangonel": {"hp": 80, "speed": 0.5, "sight": 14, "radius": 0.45, "group": "siege",
                             "attack": 40, "reach": 8.0, "minimum": 0.0, "reload": 6.0, "projectile": 4.0},
            "sim_bombard": {"hp": 90, "speed": 0.6, "sight": 14, "radius": 0.45, "group": "siege",
                            "attack": 50, "bonus": {"building": 50}, "reach": 10.0, "minimum": 0.0,
                            "reload": 6.0, "projectile": 5.0},
            "sim_cannon_galleon": {"hp": 120, "medium": "water", "speed": 1.0, "sight": 16, "radius": 0.45,
                                   "group": "ship", "attack": 40, "bonus": {"building": 60}, "reach": 12.0,
                                   "minimum": 0.0, "reload": 8.0, "projectile": 5.0},
            "sim_siege_ram": {"hp": 200, "speed": 0.6, "sight": 10, "radius": 0.45, "group": "siege",
                              "attack": 20, "bonus": {"building": 80}, "reach": 0.6, "minimum": 0.0,
                              "reload": 5.0, "projectile": 0.0},
            "foot": {"hp": 200, "speed": 1.0, "sight": 6, "radius": 0.25, "group": "infantry"},
            "horse": {"hp": 200, "speed": 1.2, "sight": 6, "radius": 0.25, "group": "cavalry"},
            "boat": {"hp": 200, "medium": "water", "speed": 1.0, "sight": 6, "radius": 0.4, "group": "ship"},
            "hut": {"hp": 500, "footprint": 2, "pop": 0, "sight": 6, "group": "building", "garrison": 5},
            "pier": {"hp": 500, "medium": "water", "footprint": 2, "pop": 0, "sight": 6, "group": "building"},
        },
        "techs": {},
    })


def _events(w: World, kind: str) -> list[dict]:
    return [e for e in w.events if e["event"] == kind]


def _fire_once(w: World, owner: int, attacker: int, target: int, *, limit: int = 24) -> int:
    receipts = w.issue({owner: [Order(attacker, "attack", w.contact_id(owner, target))]})
    if any(why for _, _, why in receipts):
        raise AssertionError(f"attack rejected: {receipts}")
    w.step()
    w.issue({owner: [Order(attacker, "idle")]})
    for _ in range(limit):
        if not w.shots:
            return w.tick
        w.step()
    raise AssertionError("shot did not resolve within step limit")


class SiegeContactsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = _rules()

    def _world(self, *, bf=None, proj=None, slots=None, water_y=12, seed=7, hz=4) -> World:
        systems = {k: v for k, v in (("battlefield", bf), ("projectiles", proj)) if v is not None}
        seats = slots or [Slot(10, team=1), Slot(20, team=1), Slot(30, team=2), Slot(40, team=3)]
        return World(Grid.plain(32, 24, water_y=water_y), seats,
                     rules=self.rules, seed=seed, hz=hz, systems=systems or None)

    def _damaged(self, w: World, ids: dict[str, int]) -> set[str]:
        return {k for k, uid in ids.items() if w.units[uid].hp < self.rules.types[w.units[uid].kind].hp}

    def test_four_siege_falloff_boundary_outside_and_no_duplicate_direct(self):
        cases = (
            ("mangonel_ground_linear_edge", "sim_mangonel", (4.0, 6.0), "foot", (10.0, 6.0), 40.0,
             {"mode": "ground"},
             {"radius": 2.0, "inner_radius": 0.5, "falloff": "linear", "scale": 1.0, "edge_scale": 0.25, "distance": "edge"},
             (("foot", (10.75, 6.0), 40.0), ("foot", (11.5, 6.0), 25.0), ("foot", (12.25, 6.0), 10.0), ("foot", (12.3, 6.0), 0.0))),
            ("bombard_line_quadratic_center", "sim_bombard", (4.0, 6.0), "foot", (10.25, 6.0), 50.0,
             {"mode": "line"},
             {"radius": 2.0, "inner_radius": 0.0, "falloff": "quadratic", "scale": 1.0, "edge_scale": 0.2, "distance": "center"},
             (("foot", (10.0, 6.5), 32.5), ("foot", (10.0, 7.0), 20.0), ("foot", (10.0, 8.0), 10.0), ("foot", (10.0, 8.05), 0.0))),
            ("cannon_galleon_water_linear_edge", "sim_cannon_galleon", (10.0, 18.0), "pier", (10.0, 13.0), 100.0,
             {"mode": "ground"},
             {"radius": 3.0, "inner_radius": 1.0, "falloff": "linear", "scale": 1.0, "edge_scale": 0.2, "distance": "edge"},
             (("boat", (11.4, 13.0), 40.0), ("boat", (12.4, 13.0), 24.0), ("boat", (13.4, 13.0), 8.0), ("boat", (13.5, 13.0), 0.0))),
            ("siege_ram_melee_structures_linear_edge", "sim_siege_ram", (8.5, 6.0), "hut", (10.0, 6.0), 100.0,
             None,
             {"radius": 3.0, "inner_radius": 1.0, "falloff": "linear", "scale": 1.0, "edge_scale": 0.25,
              "distance": "edge", "target_groups": ["structures"]},
             (("hut", (10.0, 8.0), 100.0), ("hut", (13.0, 6.0), 62.5), ("hut", (10.0, 10.0), 25.0), ("hut", (14.0, 8.0), 0.0))),
        )
        for label, kind, apos, pkind, ppos, direct, pcfg, bcfg, bystanders in cases:
            with self.subTest(case=label):
                w = self._world(bf={"weapons": {kind: bcfg}}, proj={"default": None, "weapons": {kind: pcfg}} if pcfg else None)
                atk, primary = w.spawn(10, kind, apos), w.spawn(30, pkind, ppos)
                probes = [(w.spawn(40, tk, pos), exp, self.rules.types[tk].hp) for tk, pos, exp in bystanders]
                end_tick = _fire_once(w, 10, atk, primary)
                fire, = _events(w, "fire")
                self.assertEqual(fire["flight_ticks"] == 0, pcfg is None)
                dmgs = [e for e in _events(w, "damage") if e["tick"] == end_tick]
                p_dmgs = [e for e in dmgs if e["target"] == primary]
                self.assertEqual(len(p_dmgs), 1)
                self.assertAlmostEqual(p_dmgs[0]["damage"], direct)
                self.assertAlmostEqual(w.units[primary].hp, self.rules.types[pkind].hp - direct)
                if pcfg:
                    impact, = _events(w, "impact")
                    self.assertEqual((impact["result"], impact["target"]), ("hit", primary))
                    self.assertNotIn(primary, [tid for tid, _ in impact["splash"]])
                for uid, exp, hp0 in probes:
                    self.assertEqual(len([e for e in dmgs if e["target"] == uid]), 1 if exp > 0 else 0)
                    self.assertAlmostEqual(w.units[uid].hp, hp0 - exp)

    def test_target_categories_distance_mode_and_exclusions(self):
        for label, opts, expect in (
            ("ram_structures_edge", {"target_groups": ["structures"], "distance": "edge"}, {"pier", "side_hut"}),
            ("ram_structures_center", {"target_groups": ["structures"], "distance": "center"}, {"pier"}),
            ("ram_unrestricted_edge", {"distance": "edge"}, {"pier", "side_hut", "foot"}),
        ):
            with self.subTest(case=label):
                w = self._world(bf={"weapons": {"sim_siege_ram": {"radius": 2.2, "falloff": "flat", "scale": 0.5, **opts}}})
                ram, primary = w.spawn(10, "sim_siege_ram", (8.5, 11.0)), w.spawn(30, "hut", (10.0, 11.0))
                ids = {"pier": w.spawn(30, "pier", (10.0, 13.0)), "side_hut": w.spawn(40, "hut", (13.0, 11.0)),
                       "foot": w.spawn(40, "foot", (11.5, 11.0)), "boat": w.spawn(30, "boat", (11.5, 12.5))}
                _fire_once(w, 10, ram, primary)
                self.assertEqual(self._damaged(w, ids), expect)

        for label, groups, expect in (
            ("cg_water_only", ["water"], {"boat"}),
            ("cg_land_only", ["land"], {"foot", "hut"}),
            ("cg_ship_and_hut", ["ship", "hut"], {"boat", "hut"}),
        ):
            with self.subTest(case=label):
                w = self._world(bf={"weapons": {"sim_cannon_galleon": {"radius": 2.5, "falloff": "flat", "scale": 0.5, "target_groups": groups}}},
                                proj={"default": None, "weapons": {"sim_cannon_galleon": {"mode": "ground"}}})
                cg, primary = w.spawn(10, "sim_cannon_galleon", (10.0, 18.0)), w.spawn(30, "pier", (10.0, 13.0))
                ids = {"boat": w.spawn(30, "boat", (12.0, 13.0)), "foot": w.spawn(40, "foot", (10.0, 11.5)),
                       "hut": w.spawn(40, "hut", (12.0, 11.0))}
                _fire_once(w, 10, cg, primary)
                self.assertEqual(self._damaged(w, ids), expect)

        for label, kind, mode, groups, expect in (
            ("mangonel_infantry_and_garrison", "sim_mangonel", "ground", ["infantry"], {"foot"}),
            ("bombard_mobile_only", "sim_bombard", "line", ["mobile"], {"foot", "horse"}),
        ):
            with self.subTest(case=label):
                w = self._world(bf={"weapons": {kind: {"radius": 2.5, "falloff": "flat", "scale": 0.5, "target_groups": groups}}},
                                proj={"default": None, "weapons": {kind: {"mode": mode}}})
                atk, primary, inside = w.spawn(10, kind, (4.0, 6.0)), w.spawn(30, "hut", (10.0, 6.0)), w.spawn(30, "foot", (11.2, 6.0))
                self.assertEqual(w.issue({30: [Order(inside, "board", primary)]}), ((30, inside, ""),))
                w.step()
                self.assertEqual(w.units[inside].inside, primary)
                ids = {"foot": w.spawn(40, "foot", (10.0, 7.5)), "horse": w.spawn(40, "horse", (10.0, 4.5)),
                       "hut2": w.spawn(40, "hut", (12.0, 6.0))}
                _fire_once(w, 10, atk, primary)
                self.assertEqual(self._damaged(w, ids), expect)
                self.assertEqual(w.units[inside].hp, self.rules.types["foot"].hp)

    def test_friendly_fire_and_self_damage_switches(self):
        layouts = (
            ("sim_mangonel", {"mode": "ground"}, (8.5, 6.0), "foot", (10.0, 6.0), "foot", (10.0, 7.0), (10.0, 5.0), (11.0, 6.0), 20.0),
            ("sim_bombard", {"mode": "line"}, (8.5, 6.0), "foot", (10.25, 6.0), "foot", (10.0, 7.0), (10.0, 5.0), (11.0, 6.0), 25.0),
            ("sim_cannon_galleon", {"mode": "ground"}, (10.0, 14.5), "boat", (10.0, 16.0), "boat", (11.0, 16.0), (9.0, 16.0), (10.0, 17.0), 20.0),
            ("sim_siege_ram", None, (8.6, 6.0), "hut", (10.0, 6.0), "foot", (10.0, 7.5), (10.0, 4.5), (11.5, 6.0), 10.0),
        )
        switches = (("none", False, 0, 0, 0), ("own", False, 1, 0, 0), ("own", True, 1, 0, 1),
                    ("all", False, 1, 1, 0), ("all", True, 1, 1, 1))
        for kind, pcfg, apos, pkind, ppos, bkind, own_p, ally_p, foe_p, foe_dmg in layouts:
            for mode, self_dmg, f_own, f_ally, f_self in switches:
                with self.subTest(weapon=kind, friendly=mode, self_damage=self_dmg):
                    bcfg = {"radius": 2.5, "falloff": "flat", "scale": 0.5, "friendly_fire": mode,
                            "friendly_scale": 0.0 if mode == "none" else 0.5, "self_damage": self_dmg}
                    w = self._world(bf={"weapons": {kind: bcfg}}, proj={"default": None, "weapons": {kind: pcfg}} if pcfg else None)
                    atk, primary = w.spawn(10, kind, apos), w.spawn(30, pkind, ppos)
                    own_u, ally_u, foe_u = w.spawn(10, bkind, own_p), w.spawn(20, bkind, ally_p), w.spawn(40, bkind, foe_p)
                    _fire_once(w, 10, atk, primary)
                    bh, ah, ff = self.rules.types[bkind].hp, self.rules.types[kind].hp, foe_dmg * 0.5
                    self.assertAlmostEqual(w.units[foe_u].hp, bh - foe_dmg)
                    self.assertAlmostEqual(w.units[own_u].hp, bh - ff * f_own)
                    self.assertAlmostEqual(w.units[ally_u].hp, bh - ff * f_ally)
                    self.assertAlmostEqual(w.units[atk].hp, ah - ff * f_self)

        w = self._world(bf={"weapons": {"sim_siege_ram": {
            "radius": 2.5, "falloff": "flat", "scale": 0.5, "friendly_fire": "all",
            "friendly_scale": 0.5, "self_damage": True, "target_groups": ["structures"]}}})
        ram = w.spawn(10, "sim_siege_ram", (8.6, 6.0))
        primary, own_h, ally_h = w.spawn(30, "hut", (10.0, 6.0)), w.spawn(10, "hut", (10.0, 8.0)), w.spawn(20, "hut", (10.0, 4.0))
        _fire_once(w, 10, ram, primary)
        self.assertEqual((w.units[ram].hp, w.units[own_h].hp, w.units[ally_h].hp), (200, 475.0, 475.0))

    def test_degenerate_boundaries_failure_cases_and_determinism(self):
        for bad in ({"radius": 2.0, "friendly_fire": "none", "self_damage": True},
                    {"radius": 2.0, "friendly_fire": "none", "friendly_scale": 0.5},
                    {"radius": 2.0, "friendly_fire": "own", "friendly_scale": 0.0},
                    {"radius": 2.0, "target_groups": ["structures", "structures"]},
                    {"radius": 2.0, "target_groups": "structures"},
                    {"radius": 2.0, "distance": "diagonal"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self._world(bf={"weapons": {"sim_mangonel": bad}})
        with self.assertRaises(ValueError):
            self._world(bf={"weapons": {"sim_bombard": {"radius": 2.0}}},
                        proj={"default": None, "weapons": {"sim_bombard": {"mode": "pierce"}}})

        for label, cfg, expect_edge in (
            ("zero_edge_scale", {"radius": 2.0, "falloff": "linear", "scale": 1.0, "edge_scale": 0.0}, 0.0),
            ("inner_eq_radius", {"radius": 2.0, "inner_radius": 2.0, "falloff": "linear", "scale": 0.5}, 20.0),
        ):
            with self.subTest(case=label):
                w = self._world(bf={"weapons": {"sim_mangonel": cfg}}, proj={"default": None, "weapons": {"sim_mangonel": {"mode": "ground"}}})
                atk, primary, edge_u = w.spawn(10, "sim_mangonel", (4.0, 6.0)), w.spawn(30, "foot", (10.0, 6.0)), w.spawn(40, "foot", (12.25, 6.0))
                _fire_once(w, 10, atk, primary)
                self.assertAlmostEqual(w.units[edge_u].hp, 200.0 - expect_edge)
                self.assertEqual(len([e for e in _events(w, "damage") if e["target"] == edge_u]), 1 if expect_edge > 0 else 0)

        for on_miss, expect_splash in (("none", False), ("splash", True)):
            with self.subTest(on_miss=on_miss):
                w = self._world(bf={"weapons": {"sim_mangonel": {"radius": 2.0, "falloff": "flat", "scale": 0.5, "on_miss": on_miss}}},
                                proj={"default": None, "weapons": {"sim_mangonel": {"mode": "ground"}}})
                atk, target = w.spawn(10, "sim_mangonel", (4.0, 6.0)), w.spawn(30, "foot", (10.0, 6.0))
                w.issue({10: [Order(atk, "attack", w.contact_id(10, target))]})
                w.step()
                w.kill(w.units[atk], 0)
                w.issue({30: [Order(target, "move", point=(11.2, 6.0))]})
                fork = w.fork()
                while w.shots:
                    w.step()
                    fork.step()
                self.assertEqual((w.checksum(), w.events), (fork.checksum(), fork.events))
                impact, = _events(w, "impact")
                self.assertEqual((impact["target"], impact["result"]), (None, "indirect" if expect_splash else "miss"))
                self.assertEqual(len(_events(w, "damage")), 1 if expect_splash else 0)
                self.assertAlmostEqual(w.units[target].hp, 180.0 if expect_splash else 200.0)

        def run_baseline(attach_empty: bool):
            w = self._world(slots=[Slot(5, team=1), Slot(9, team=2)], water_y=24)
            if attach_empty:
                w.battlefield = Battlefield({})
            _fire_once(w, 5, w.spawn(5, "sim_mangonel", (4.0, 6.0)), w.spawn(9, "foot", (10.0, 6.0)))
            return w

        base, empty = run_baseline(False), run_baseline(True)
        self.assertEqual((base.checksum(), base.events), (empty.checksum(), empty.events))
        self.assertEqual({k: v.getstate() for k, v in base.streams.items()},
                         {k: v.getstate() for k, v in empty.streams.items()})


if __name__ == "__main__":
    unittest.main()
