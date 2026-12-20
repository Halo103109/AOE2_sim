"""Offline tests reconciling non-Dark-Age starting techs across World and accounting."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import _initial_techs, summarize
from sim.economy import audit
from sim.session import Session

REFERENCE_RULES = Path(__file__).resolve().parents[1] / "reference.json"
STANDARD_RULES = Path(__file__).resolve().parents[1] / "standard.json"
BUDGET = (2000, 2000, 2000, 1000)


def _rules_from(base_path: Path, *, civs: dict | None = None, tech_patches: dict | None = None,
                extra_techs: dict | None = None) -> Rules:
    doc = Rules.load(base_path).export()
    if tech_patches:
        for name, patch in tech_patches.items():
            doc["techs"][name].update(patch)
    if extra_techs:
        for name, body in extra_techs.items():
            doc["techs"][name] = body
    if civs is not None:
        doc["civilizations"] = civs
    return Rules.from_dict(doc)


def _fast_age_patches() -> dict:
    return {
        "feudal": {"requires": [], "seconds": 1.0, "cost": [100, 0, 0, 0]},
        "castle_age": {"requires": [], "seconds": 1.0, "cost": [150, 0, 50, 0]},
        "imperial": {"requires": [], "seconds": 1.0, "cost": [200, 0, 100, 0]},
        "fletching": {"requires": [], "seconds": 1.0, "cost": [40, 0, 20, 0]},
        "forging": {"requires": [], "seconds": 1.0, "cost": [40, 0, 0, 0]},
        "crossbows": {"requires": [], "seconds": 1.0, "cost": [50, 0, 25, 0]},
    }


def _civ_fixture() -> dict:
    return {
        "maritime": {
            "label": "Maritime",
            "on_research": {
                "feudal": [{"targets": ["fishing_ship"], "multiply": {"work_multiplier": 1.1}}],
                "castle_age": [{"targets": ["fishing_ship"], "multiply": {"work_multiplier": 1.15}}],
                "imperial": [{"targets": ["fishing_ship"], "multiply": {"work_multiplier": 1.2}}],
            },
        },
        "late_bloomer": {
            "label": "Late Bloomer",
            "disabled": ["scale"],
            "on_research": {
                "castle_age": [{"targets": ["villager"], "add": {"hp": 5}}],
                "imperial": [{"targets": ["villager"], "add": {"hp": 10}}],
                "fletching": [{"targets": ["archer"], "add": {"hp": 5}}],
            },
        },
        "plain_civ": {
            "label": "Plain Civ",
            "effects": [{"targets": ["villager"], "add": {"capacity": 2}}],
        },
    }


class InitialCivTechReconcileTest(unittest.TestCase):
    def test_age_start_matrix_across_civs_and_no_trigger_on_builtin_rules(self):
        expected = {
            "maritime": {
                1: [],
                2: ["feudal"],
                3: ["feudal", "castle_age"],
                4: ["feudal", "castle_age", "imperial"],
            },
            "late_bloomer": {
                1: [],
                2: [],
                3: ["castle_age"],
                4: ["castle_age", "imperial"],
            },
            "plain_civ": {1: [], 2: [], 3: [], 4: []},
            "": {1: [], 2: [], 3: [], 4: []},
        }
        for base_path in (REFERENCE_RULES, STANDARD_RULES):
            rules = _rules_from(base_path, civs=_civ_fixture())
            for civ, by_age in expected.items():
                for age, want in by_age.items():
                    with self.subTest(base=base_path.name, civ=civ, age=age):
                        w = World(
                            Grid.plain(16, 12, water_y=6),
                            [Slot(1, age=age, civ=civ, stock=BUDGET)],
                            rules=rules,
                            hz=2,
                            trace=True,
                        )
                        self.assertEqual(w.players[1].techs, want)
                        self.assertEqual(_initial_techs(w, w.players[1].slot), want)
                        report = summarize(w)
                        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
                        self.assertEqual(report["players"]["1"]["techs"], want)

        # Hybrid age tech (global effect + civ on_research): included once for triggered and untriggered seats.
        hybrid_rules = _rules_from(
            REFERENCE_RULES,
            tech_patches={"feudal": {"effects": [{"targets": ["villager"], "add": {"hp": 5}}]}},
            civs=_civ_fixture(),
        )
        w = World(
            Grid.plain(16, 12, water_y=6),
            [
                Slot(1, age=1, civ="maritime"),
                Slot(2, age=2, civ="maritime"),
                Slot(3, age=2, civ="plain_civ"),
                Slot(4, age=2, civ=""),
            ],
            rules=hybrid_rules,
            hz=2,
            trace=True,
        )
        self.assertEqual(w.players[1].techs, [])
        self.assertEqual(w.players[2].techs, ["feudal"])
        self.assertEqual(w.players[3].techs, ["feudal"])
        self.assertEqual(w.players[4].techs, ["feudal"])
        for pid in (1, 2, 3, 4):
            self.assertEqual(_initial_techs(w, w.players[pid].slot), w.players[pid].techs)
        report = summarize(w)
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])

    def test_same_age_tech_tie_break_sorting_and_slot_techs_order(self):
        # Insert age-2 techs in reverse alphabetical order to verify (new_age, name) sort parity.
        extra = {
            "z_feudal": {
                "producer": "town_center",
                "age": 1,
                "new_age": 2,
                "seconds": 1.0,
                "cost": [0, 0, 0, 0],
                "effects": [{"targets": ["villager"], "add": {"hp": 1}}],
            },
            "m_feudal": {
                "producer": "town_center",
                "age": 1,
                "new_age": 2,
                "seconds": 1.0,
                "cost": [0, 0, 0, 0],
            },
            "a_feudal": {
                "producer": "town_center",
                "age": 1,
                "new_age": 2,
                "seconds": 1.0,
                "cost": [0, 0, 0, 0],
            },
        }
        civs = {
            "civ_a": {
                "label": "Civ A",
                "on_research": {
                    "m_feudal": [{"targets": ["villager"], "add": {"hp": 2}}],
                    "a_feudal": [{"targets": ["villager"], "add": {"hp": 3}}],
                },
            },
            "civ_b": {
                "label": "Civ B",
                "on_research": {
                    "m_feudal": [{"targets": ["villager"], "add": {"hp": 2}}],
                },
            },
        }
        rules = _rules_from(REFERENCE_RULES, tech_patches=_fast_age_patches(), extra_techs=extra, civs=civs)
        slots = [
            Slot(2, team=1, age=2, civ="civ_a", techs=("forging", "fletching"), stock=BUDGET),
            Slot(5, team=2, age=2, civ="civ_b", techs=("fletching", "forging"), stock=BUDGET),
            Slot(11, team=None, age=2, civ="", techs=("scale",), stock=BUDGET),
        ]
        w = World(Grid.plain(24, 16), slots, rules=rules, hz=2, trace=True)
        self.assertEqual(w.players[2].techs, ["a_feudal", "m_feudal", "z_feudal", "forging", "fletching"])
        self.assertEqual(w.players[5].techs, ["m_feudal", "z_feudal", "fletching", "forging"])
        self.assertEqual(w.players[11].techs, ["z_feudal", "scale"])
        for pid in (2, 5, 11):
            self.assertEqual(_initial_techs(w, w.players[pid].slot), w.players[pid].techs)

        # Follow up with in-game age-up + upgrade to verify replay preserves exact order.
        tc2 = w.spawn(2, "town_center", (5, 5))
        rng2 = w.spawn(2, "range", (10.5, 5.5))
        w.spawn(2, "archer", (13, 5))
        w.advance({2: [Order(tc2, "research", item="castle_age")]}, until=2.0)
        w.advance({2: [Order(rng2, "research", item="crossbows")]}, until=4.0)

        self.assertEqual(
            w.players[2].techs,
            ["a_feudal", "m_feudal", "z_feudal", "forging", "fletching", "castle_age", "crossbows"],
        )
        self.assertEqual(
            _initial_techs(w, w.players[2].slot),
            ["a_feudal", "m_feudal", "z_feudal", "forging", "fletching"],
        )
        audit(w)
        report = summarize(w)
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        self.assertEqual(report["players"]["2"]["entities"]["by_kind"]["crossbowman"]["upgraded_in"], 1)

    def test_non_contiguous_multi_seat_asymmetric_in_game_research_and_seeds(self):
        rules = _rules_from(REFERENCE_RULES, tech_patches=_fast_age_patches(), civs=_civ_fixture())

        def run_match(seed: int) -> dict:
            slots = [
                Slot(3, team=1, age=2, civ="maritime", techs=("fletching",), stock=BUDGET),
                Slot(7, team=1, age=3, civ="late_bloomer", stock=BUDGET),
                Slot(19, team=None, age=4, civ="plain_civ", stock=BUDGET),
                Slot(42, team=2, age=1, civ="", stock=BUDGET),
            ]
            w = World(Grid.plain(36, 20, water_y=12), slots, rules=rules, seed=seed, hz=2, trace=True)
            tc3 = w.spawn(3, "town_center", (5, 5))
            tc7 = w.spawn(7, "town_center", (13, 5))
            sm7 = w.spawn(7, "smith", (17.5, 5.5))
            rng19 = w.spawn(19, "range", (23.5, 5.5))
            w.spawn(19, "archer", (26, 5))
            tc42 = w.spawn(42, "town_center", (31, 5))

            receipts = w.advance(
                {
                    3: [Order(tc3, "research", item="castle_age")],
                    7: [Order(tc7, "research", item="imperial"), Order(sm7, "research", item="fletching")],
                    19: [Order(rng19, "research", item="crossbows")],
                    42: [Order(tc42, "research", item="feudal")],
                },
                until=2.0,
            )
            self.assertFalse(any(reason for _, _, reason in receipts), receipts)

            # _initial_techs must reflect starting state only, never endgame p.techs.
            self.assertEqual(_initial_techs(w, w.players[3].slot), ["feudal", "fletching"])
            self.assertEqual(w.players[3].techs, ["feudal", "fletching", "castle_age"])
            self.assertEqual(_initial_techs(w, w.players[7].slot), ["castle_age"])
            self.assertEqual(w.players[7].techs, ["castle_age", "imperial", "fletching"])
            self.assertEqual(_initial_techs(w, w.players[19].slot), [])
            self.assertEqual(w.players[19].techs, ["crossbows"])
            self.assertEqual(_initial_techs(w, w.players[42].slot), [])
            self.assertEqual(w.players[42].techs, ["feudal"])

            audit(w)
            report = summarize(w)
            self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
            self.assertEqual(set(report["players"]), {"3", "7", "19", "42"})
            self.assertEqual(set(report["teams"]), {"team:1", "team:2", "solo:19"})
            return report

        for seed in (0, 7, 19):
            with self.subTest(seed=seed):
                r1 = run_match(seed)
                r2 = run_match(seed)
                self.assertEqual(json.dumps(r1, sort_keys=True), json.dumps(r2, sort_keys=True))

    def test_disabled_techs_and_disabled_upgrade_targets(self):
        civs = {
            "no_feudal": {
                "label": "No Feudal",
                "disabled": ["feudal"],
            },
            "selective": {
                "label": "Selective",
                "disabled": ["scale", "crossbowman"],
                "on_research": {
                    "feudal": [{"targets": ["villager"], "add": {"hp": 5}}],
                    "castle_age": [{"targets": ["villager"], "add": {"hp": 5}}],
                },
            },
        }
        rules = _rules_from(REFERENCE_RULES, tech_patches=_fast_age_patches(), civs=civs)
        w = World(
            Grid.plain(24, 16),
            [
                Slot(1, age=2, civ="no_feudal", stock=BUDGET),
                Slot(2, age=3, civ="selective", techs=("crossbows",), stock=BUDGET),
            ],
            rules=rules,
            hz=2,
            trace=True,
        )
        self.assertEqual(w.players[1].techs, [])
        self.assertEqual(_initial_techs(w, w.players[1].slot), [])
        self.assertEqual(w.players[2].techs, ["feudal", "castle_age", "crossbows"])
        self.assertEqual(_initial_techs(w, w.players[2].slot), ["feudal", "castle_age", "crossbows"])
        # Disabled upgrade target keeps archer unaliased even when crossbows is in slot.techs.
        self.assertNotIn("archer", w.players[2].aliases)

        sm2 = w.spawn(2, "smith", (8.5, 8.5))
        w.spawn(2, "archer", (11, 8))
        w.advance({2: [Order(sm2, "research", item="fletching")]}, until=2.0)
        report = summarize(w)
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])

        # Negative validation checks in World.__init__ and Rules.from_dict.
        with self.assertRaisesRegex(ValueError, "invalid starting technology"):
            World(Grid.plain(12, 12), [Slot(1, age=2, civ="selective", techs=("scale",))], rules=rules)
        with self.assertRaisesRegex(ValueError, "invalid on_research technology"):
            _rules_from(
                REFERENCE_RULES,
                civs={
                    "bad": {
                        "disabled": ["feudal"],
                        "on_research": {"feudal": [{"targets": ["villager"], "add": {"hp": 5}}]},
                    }
                },
            )
        global_feudal_rules = _rules_from(
            REFERENCE_RULES,
            tech_patches={"feudal": {"effects": [{"targets": ["villager"], "add": {"hp": 5}}]}},
            civs={"no_feudal": {"disabled": ["feudal"]}},
        )
        with self.assertRaisesRegex(ValueError, "invalid starting technology"):
            World(Grid.plain(12, 12), [Slot(1, age=2, civ="no_feudal")], rules=global_feudal_rules)

        # Direct _initial_techs check never admits disabled, unknown, age, or duplicate slot techs.
        synthetic_slot = Slot(
            2,
            age=3,
            civ="selective",
            techs=("scale", "unknown_tech", "feudal", "fletching", "fletching"),
        )
        self.assertEqual(_initial_techs(w, synthetic_slot), ["feudal", "castle_age", "fletching"])

    def test_session_reload_checkpoint_and_world_or_session_fork_reconciliation(self):
        rules = _rules_from(REFERENCE_RULES, tech_patches=_fast_age_patches(), civs=_civ_fixture())
        scen = {
            "schema": "sim.scenario.v1",
            "map": {"width": 28, "height": 18, "water_y": 10},
            "hz": 2,
            "seed": 13,
            "limit_s": 60,
            "slots": [
                {"id": 2, "team": 1, "age": 2, "civ": "maritime", "techs": ["fletching"], "stock": list(BUDGET)},
                {"id": 9, "team": 2, "age": 3, "civ": "late_bloomer", "stock": list(BUDGET)},
                {"id": 15, "team": None, "age": 1, "civ": "plain_civ", "stock": list(BUDGET)},
            ],
            "units": [
                {"label": "tc2", "owner": 2, "kind": "town_center", "pos": [5, 5]},
                {"label": "dock2", "owner": 2, "kind": "dock", "pos": [5.5, 11.5]},
                {"label": "ship2", "owner": 2, "kind": "fishing_ship", "pos": [8.5, 11.5]},
                {"label": "tc9", "owner": 9, "kind": "town_center", "pos": [16, 5]},
                {"label": "tc15", "owner": 15, "kind": "town_center", "pos": [23, 5]},
            ],
            "nodes": [
                {"label": "fish", "kind": "food", "pos": [9.5, 11.5], "amount": 100, "medium": "water"},
            ],
        }
        sess = Session.scenario(scen, rules=rules, interval=2, manual=[2, 9, 15])
        w0 = sess._world
        tc2 = next(u.id for u in w0.units.values() if u.owner == 2 and u.kind == "town_center")
        tc9 = next(u.id for u in w0.units.values() if u.owner == 9 and u.kind == "town_center")
        tc15 = next(u.id for u in w0.units.values() if u.owner == 15 and u.kind == "town_center")

        # Turn 1: seat 2 starts castle_age, seat 15 starts feudal.
        sess.step({2: [Order(tc2, "research", item="castle_age")], 9: [], 15: [Order(tc15, "research", item="feudal")]})
        # Fork session after turn 1 and diverge: forked branch researches imperial on seat 9.
        forked_sess = sess.fork()
        sess.step({2: [], 9: [], 15: []})
        forked_sess.step({2: [], 9: [Order(tc9, "research", item="imperial")], 15: []})
        forked_sess.step({2: [], 9: [], 15: []})

        orig_report = summarize(sess._world)
        fork_report = summarize(forked_sess._world)
        self.assertTrue(orig_report["reconciliation"]["ok"], orig_report["reconciliation"]["errors"])
        self.assertTrue(fork_report["reconciliation"]["ok"], fork_report["reconciliation"]["errors"])
        self.assertEqual(orig_report["players"]["2"]["techs"], ["feudal", "fletching", "castle_age"])
        self.assertEqual(orig_report["players"]["9"]["techs"], ["castle_age"])
        self.assertEqual(fork_report["players"]["9"]["techs"], ["castle_age", "imperial"])
        self.assertEqual(orig_report["players"]["15"]["techs"], ["feudal"])

        # Full Session save/reload reproduces identical accounting report.
        reloaded = Session.loads(sess.dumps())
        self.assertEqual(summarize(reloaded._world), orig_report)

        # Checkpoint reload at turn 1 reconciles cleanly and diverges via a new research branch.
        at1 = Session.loads(sess.dumps(), at=1)
        at1_report = summarize(at1._world)
        self.assertTrue(at1_report["reconciliation"]["ok"], at1_report["reconciliation"]["errors"])
        at1_tc9 = next(u.id for u in at1._world.units.values() if u.owner == 9 and u.kind == "town_center")
        at1.step({2: [], 9: [Order(at1_tc9, "research", item="imperial")], 15: []})
        at1.step({2: [], 9: [], 15: []})
        self.assertEqual(summarize(at1._world), fork_report)

        # Direct World.fork() also preserves initial techs and reconciles independently.
        w_fork = sess._world.fork()
        w_fork.advance({9: [Order(tc9, "research", item="imperial")]}, until=w_fork.time + 2.0)
        wf_report = summarize(w_fork)
        self.assertTrue(wf_report["reconciliation"]["ok"], wf_report["reconciliation"]["errors"])
        self.assertEqual(wf_report["players"]["9"]["techs"], ["castle_age", "imperial"])
        self.assertEqual(sess._world.players[9].techs, ["castle_age"])

    def test_negative_tampered_techs_and_dropped_events_are_detected(self):
        rules = _rules_from(REFERENCE_RULES, tech_patches=_fast_age_patches(), civs=_civ_fixture())
        base = World(
            Grid.plain(24, 16, water_y=8),
            [
                Slot(1, age=2, civ="maritime", techs=("fletching",), stock=BUDGET),
                Slot(2, age=3, civ="late_bloomer", stock=BUDGET),
            ],
            rules=rules,
            hz=2,
            trace=True,
        )
        tc1 = base.spawn(1, "town_center", (5, 4))
        base.advance({1: [Order(tc1, "research", item="castle_age")]}, until=2.0)
        self.assertTrue(summarize(base)["reconciliation"]["ok"])

        def drop_researched_event(w: World) -> None:
            idx = next(i for i, ev in enumerate(w.events) if ev["event"] == "researched")
            w.events.pop(idx)
            w.counts["researched"] -= 1

        def forge_duplicate_initial_age_research(w: World) -> None:
            w.event("researched", 0, owner=1, item="feudal", age=2)

        def sneak_disabled_slot_tech(w: World) -> None:
            w.players[2].slot = Slot(2, age=3, civ="late_bloomer", techs=("scale",), stock=BUDGET)
            w.players[2].techs.append("scale")

        cases = [
            ("unlogged_tech_appended", {"techs_mismatch"}, lambda w: w.players[1].techs.append("imperial")),
            ("initial_trigger_removed", {"techs_mismatch"}, lambda w: w.players[1].techs.remove("feudal")),
            ("tech_order_swapped", {"techs_mismatch"}, lambda w: w.players[1].techs.reverse()),
            ("disabled_tech_in_player", {"techs_mismatch"}, lambda w: w.players[2].techs.append("scale")),
            ("dropped_researched_event", {"techs_mismatch"}, drop_researched_event),
            (
                "duplicate_initial_age_event",
                {"invalid_tech_profile", "techs_mismatch", "researched_not_queued"},
                forge_duplicate_initial_age_research,
            ),
            ("disabled_tech_in_slot_and_player", {"techs_mismatch"}, sneak_disabled_slot_tech),
        ]
        for label, expected_codes, tamper in cases:
            with self.subTest(label=label):
                broken = deepcopy(base)
                tamper(broken)
                report = summarize(broken)
                self.assertFalse(report["reconciliation"]["ok"])
                got_codes = {err["code"] for err in report["reconciliation"]["errors"]}
                self.assertTrue(expected_codes <= got_codes, f"{label}: expected {expected_codes}, got {got_codes}")


if __name__ == "__main__":
    unittest.main()
