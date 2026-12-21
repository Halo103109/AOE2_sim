"""In-flight projectile replay/fork and volley shot-budget checks on Session."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Order, Rules, match
from sim.session import Limits, ReplayError, Session
from sim.session.codec import digest


def _scenario(systems=None):
    cfg = dict(
        schema="sim.scenario.v1", map=dict(width=36, height=28), seed=19, hz=4, limit_s=30,
        slots=[dict(id=2, team=1), dict(id=5, team=1), dict(id=9, team=2)],
        units=[
            dict(label="twr", kind="tower", owner=2, pos=[10.0, 12.0], hp=800, garrison=2),
            dict(label="ally", kind="knight", owner=5, pos=[11.5, 12.0]),
            dict(label="foe", kind="knight", owner=9, pos=[16.5, 12.0]),
        ],
    )
    if systems is not None:
        cfg["systems"] = systems
    return cfg


def _systems(volley=None):
    return dict(
        timing={},
        projectiles=dict(weapons=dict(tower=dict(mode="line", spread=0.25),
                                      archer=dict(mode="line", spread=0.25))),
        volley=volley if volley is not None else dict(
            weapons=dict(tower=dict(every=1, max_extra=2, anonymous=1)),
        ),
        auras=dict(effects=[dict(name="cmd", source="knight", targets=["tower", "archer"],
                                 radius=4.0, relation="allies", reload=0.35, attack=4.0, regen=4.0)]),
    )


def _mutate(game, change):
    envelope = json.loads(game.dumps())
    change(envelope["payload"])
    envelope["sha256"] = digest(envelope["payload"])
    return json.dumps(envelope)


class SessionFlightTests(unittest.TestCase):
    def test_fine_combat_midflight_export_restore_replay_and_fork(self):
        game = Session.scenario(_scenario(_systems()), seed=19)
        self.assertEqual(game.seats, (2, 5, 9))
        recorded = {s: [game.frame(s)] for s in game.seats}

        def advance(ticks=1):
            game.step({s: [] for s in game.required}, ticks=ticks)
            for s in game.seats:
                recorded[s].append(game.frame(s))

        # Tick 1: tower fires 3-arrow volley (1 base + 2 garrison) under aura; none have landed yet.
        advance(ticks=1)
        events = game.referee_events()
        launches = [e for e in events if e["event"] == "launch"]
        self.assertEqual(len(launches), 3)
        self.assertEqual([e["shots"] for e in events if e["event"] == "fire"], [3])
        self.assertEqual([e for e in events if e["event"] in ("impact", "damage")], [])
        self.assertEqual([e["amount"] for e in events if e["event"] == "regen"], [1.0])

        mid_bytes, mid_sig = game.dumps(), game.checksum
        self.assertEqual(json.loads(mid_bytes)["payload"]["schema"], "sim.session.v1")
        with patch.object(Path, "open", side_effect=AssertionError("unexpected file read")):
            restored = Session.loads(mid_bytes, expected=mid_sig)
        self.assertEqual((restored.dumps(), restored.checksum), (mid_bytes, mid_sig))

        # Fork mid-flight before contact: foe dodges perpendicularly and ally leaves aura radius.
        branch = game.fork()
        foe, ally = branch.observe(9).own[0].id, branch.observe(5).own[0].id
        dodge = {2: [], 5: [Order(ally, "move", point=(3.0, 24.0))],
                 9: [Order(foe, "move", point=(16.5, 25.0))]}
        branch.step(dodge, ticks=6)
        self.assertEqual((game.dumps(), game.checksum), (mid_bytes, mid_sig))
        ids = {x["missile"] for x in launches}
        self.assertEqual([e["result"] for e in branch.referee_events()
                          if e["event"] == "impact" and e["missile"] in ids], ["miss"] * 3)

        # Continue original and restored identically through impact and fractional-tick reloads.
        for ticks in (5, 9):
            advance(ticks=ticks)
            restored.step({2: [], 5: [], 9: []}, ticks=ticks)
        self.assertEqual((game.dumps(), game.checksum), (restored.dumps(), restored.checksum))
        self.assertEqual(game.referee_report(), restored.referee_report())
        self.assertEqual(game.referee_events(), restored.referee_events())

        # Inherited aura attack (+4 => 5+4-2=7 dmg), volley=3, fractional timing (2.8 ticks), regen.
        all_events = game.referee_events()
        self.assertEqual([(e["result"], e["damage"]) for e in all_events
                          if e["event"] == "impact" and e["missile"] in ids], [("hit", 7.0)] * 3)
        self.assertEqual([e["tick"] for e in all_events if e["event"] == "fire"],
                         [1, 4, 7, 10, 13, 15])
        self.assertGreater(len([e for e in all_events if e["event"] == "regen"]), 1)

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "flights.json"
            final_sig = game.save(path)
            self.assertEqual(Session.verify(path, expected=final_sig), game.turn)
            for seat in game.seats:
                self.assertEqual(Session.replay(path, seat, expected=final_sig), tuple(recorded[seat]))
            rewound = Session.load(path, expected=final_sig, at=1)
            self.assertEqual((rewound.dumps(), rewound.checksum), (mid_bytes, mid_sig))
            rewound.step(dodge, ticks=6)
            self.assertEqual(rewound.dumps(), branch.dumps())

    def test_arena_fine_combat_midflight_roundtrip_and_old_config_unchanged(self):
        plain = Session.arena(dict(left="archer:2", right="knight:2", distance=8, limit_s=20), seed=7)
        self.assertNotIn("systems", json.loads(plain.dumps())["payload"]["start"]["config"])

        cfg = dict(left="archer:2,knight:1", right="knight:2", distance=4, limit_s=20,
                   systems=_systems(dict(weapons=dict(archer=dict(base=2, every=1, max_extra=0)))))
        game = Session.arena(cfg, seed=7)
        game.step(ticks=3)
        self.assertTrue(any(e["event"] == "launch" for e in game.referee_events()))
        self.assertFalse(any(e["event"] == "impact" for e in game.referee_events()))
        loaded = Session.loads(game.dumps(), expected=game.checksum)
        game.step(ticks=8)
        loaded.step(ticks=8)
        self.assertEqual(game.dumps(), loaded.dumps())
        self.assertTrue(any(e["event"] == "impact" for e in loaded.referee_events()))

    def test_volley_budget_enforced_across_arena_scenario_match_and_replay(self):
        limits = Limits(shots=15)  # reference baseline: castle shots(5) + garrison(20)//2 = 15

        def make_arena(volley, lim=limits, rules=None):
            return Session.arena(
                dict(left="archer:1", right="knight:1", distance=8, systems=dict(volley=volley)),
                limits=lim, rules=rules,
            )

        def make_scenario(volley, lim=limits, rules=None):
            return Session.scenario(_scenario(dict(volley=volley)), limits=lim, rules=rules)

        def make_match(volley, lim=limits, rules=None):
            book = match.openings()
            book["systems"] = dict(volley=volley)
            return Session.match(dict(teams=[1, 2, 1], limit_s=30), book=book, limits=lim, rules=rules)

        cases = [
            ("tower_default_ok", dict(weapons=dict(tower=dict(every=1, max_extra=14))), True),
            ("tower_default_over", dict(weapons=dict(tower=dict(every=1, max_extra=15))), False),
            ("castle_default_ok", dict(weapons=dict(castle=dict(every=1, max_extra=10))), True),
            ("castle_default_over", dict(weapons=dict(castle=dict(every=1, max_extra=11))), False),
            ("zero_base_ok", dict(weapons=dict(tower=dict(base=0, every=1, max_extra=15))), True),
            ("zero_base_over", dict(weapons=dict(tower=dict(base=0, every=1, max_extra=16))), False),
            ("explicit_over", dict(weapons=dict(archer=dict(base=10, every=1, max_extra=6))), False),
            ("huge_base", dict(weapons=dict(archer=dict(base=10**9, every=1, max_extra=0))), False),
            ("huge_extra", dict(weapons=dict(archer=dict(every=1, max_extra=10**9))), False),
            ("zero_degrade", dict(weapons=dict(tower=dict(base=0, every=1, max_extra=0))), True),
        ]
        sources = [("arena", make_arena, "sim.arena.setup"),
                   ("scenario", make_scenario, "sim.scenario.reset"),
                   ("match", make_match, "sim.match.setup")]
        for mode, builder, target in sources:
            for label, volley, allowed in cases:
                with self.subTest(mode=mode, case=label):
                    if allowed:
                        self.assertGreaterEqual(len(builder(volley).seats), 2)
                    else:
                        with patch(target, side_effect=AssertionError("allocated past budget")):
                            with self.assertRaisesRegex(ReplayError, "budget"):
                                builder(volley)

        # Civ shot modifier raises omitted base; explicit base overrides spec.shots.
        data = Rules.load().export()
        data["civilizations"] = dict(
            volley_civ=dict(label="V", effects=[dict(targets=["tower"], add=dict(shots=5))]),
        )
        mod_rules, mod_lim = Rules.from_dict(data), Limits(shots=20)
        make_scenario(dict(weapons=dict(tower=dict(every=1, max_extra=14))), lim=mod_lim, rules=mod_rules)
        make_scenario(dict(weapons=dict(tower=dict(base=1, every=1, max_extra=19))), lim=mod_lim, rules=mod_rules)
        with patch("sim.scenario.reset", side_effect=AssertionError("allocated past budget")):
            for volley in (dict(weapons=dict(tower=dict(every=1, max_extra=15))),
                           dict(weapons=dict(tower=dict(base=1, every=1, max_extra=20)))):
                with self.assertRaisesRegex(ReplayError, "volley shot count"):
                    make_scenario(volley, lim=mod_lim, rules=mod_rules)

        # Tightened Limits on loads() and tampered archives across arena/scenario/match fail pre-alloc.
        heavy = make_scenario(dict(weapons=dict(tower=dict(base=10, every=1, max_extra=8))),
                              lim=Limits(shots=20))
        with patch("sim.scenario.reset", side_effect=AssertionError("allocated past budget")):
            with self.assertRaisesRegex(ReplayError, "volley shot count"):
                Session.loads(heavy.dumps(), limits=limits)
        for builder, target, key in ((make_arena, "sim.arena.setup", "config"),
                                     (make_scenario, "sim.scenario.reset", "config"),
                                     (make_match, "sim.match.setup", "book")):
            tampered = _mutate(builder(dict(weapons={})), lambda b, k=key: b["start"][k]["systems"][
                "volley"]["weapons"].update(archer=dict(every=1, max_extra=10**6)))
            with patch(target, side_effect=AssertionError("allocated past budget")):
                with self.assertRaisesRegex(ReplayError, "budget"):
                    Session.loads(tampered)

        # Malformed or path-like volley configs fail cleanly without touching external files.
        ref_rules = Rules.load()
        with patch.object(Path, "open", side_effect=AssertionError("unexpected file read")):
            for bad in (None, "external.json", {}, dict(weapons=dict(tower=dict(every=0, max_extra=1))),
                        dict(weapons=dict(tower=dict(base=True, every=1, max_extra=1))),
                        dict(weapons=dict(tower=dict(every=1, max_extra=-1)))):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    make_scenario(bad, rules=ref_rules)


if __name__ == "__main__":
    unittest.main()
