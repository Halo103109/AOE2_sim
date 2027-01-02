"""Frozen Studio behavior, research isolation, and opt-in private-data checks."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from sim import Grid, converted
from sim.accounting import summarize
from sim.per.host_catalog import Catalog
from sim.per.host_restart import machine_digest
from sim.per.host_services import Services
from sim.per.sources import MappingSource
from sim.rules import digest
from sim.studio import archive, branch, scenes
from sim.studio.battle import Battle
from sim.studio.packages import LocalAI, registry
from sim.tests import studio_standin as standin
from tools import behavior_matrix as matrix
from tools.behavior_profile import VARIANTS, build_research, freeze_research, restore_research


def _snapshot(battle):
    return (battle.world.checksum(), digest(battle.world.events),
            {k: machine_digest(battle.s.controllers[k]) for k in battle.s.scripts},
            dict(battle.decisions), dict(battle.orders), dict(battle.failed), dict(battle.approximations))


class BehaviorProfile(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        book = deepcopy(standin.BOOK)
        book["systems"].pop("navigation", None)
        del book["economy"]["gather_access"]
        self.enterContext(patch.object(converted, "BOOK", digest(book)))
        self.profile = replace(standin.profiles()["match"], options=book)
        text = b"(defrule (true) => (set-strategic-number sn-wood-gatherer-percentage 100) (disable-self))"
        self.ai = LocalAI("Test", MappingSource({"p": text}), "p", approximate=True, gather=True)
        self.scripts = {"p": self.ai}
        self.cfg = dict(mode="match", seed=771, seats=[dict(ai="p", difficulty="extreme"), {}])

    def make(self, name="baseline", **kw):
        return build_research(self.cfg, self.profile, variant=name, scripts=self.scripts, **kw)

    def studio(self):
        return Battle(scenes.build(self.cfg, self.profile, scripts=self.scripts))

    def test_only_declared_changes_and_no_shared_mutation(self):
        old, cfg = deepcopy(self.profile.options), deepcopy(self.cfg)
        inputs = set()
        for name in VARIANTS:
            for rally in (False, True):
                expected = deepcopy(old)
                if name in ("navigation", "combined"):
                    expected["systems"]["navigation"] = {}
                if name in ("gather_access", "combined"):
                    expected["economy"]["gather_access"] = {}
                if rally:
                    expected["systems"]["construction"]["independent_rally"] = True
                battle = self.make(name, independent_rally=rally)
                self.assertEqual(expected, battle.book)
                self.assertEqual(expected["systems"], battle.world.systems.settings)
                self.assertEqual(battle.s.controllers[1].independent_rally, rally)
                for gov in (battle.s.controllers[1].support, battle.s.controllers[2]):
                    self.assertEqual(gov.gather_access is not None, "gather_access" in expected["economy"])
                battle.book.clear()
                battle.identity.clear()
                self.assertEqual(battle.book, expected)
                self.assertEqual(battle.identity["opening"], digest(expected))
                self.assertEqual(battle.identity["base_opening"], converted.BOOK)
                self.assertFalse(battle.identity["training_eligible"])
                self.assertFalse(battle.summary()["trainingEligible"])
                self.assertEqual(battle.identity.get("independent_rally", False), rally)
                inputs.add(battle.identity["inputs"])
                if expected != old:
                    with self.assertRaises(ValueError):
                        converted.verified("match", self.profile.rules, battle.book)
        self.assertEqual(len(inputs), 8)
        self.assertEqual((old, cfg), (self.profile.options, self.cfg))

    def test_reactions_are_opt_in_and_bound_to_the_difficulty_and_each_seat(self):
        source = b"""
#load-if-defined DIFFICULTY-EASY
(defrule (difficulty == easy) =>
  (set-difficulty-parameter ability-to-maintain-distance 100)
  (set-difficulty-parameter ability-to-dodge-missiles 100)
  (set-goal 1 3) (disable-self))
#end-if
#load-if-defined DIFFICULTY-MODERATE
(defrule (difficulty == moderate) => (set-goal 1 2) (disable-self))
#end-if
"""
        self.scripts["p"] = LocalAI("Settings", MappingSource({"p": source}), "p")
        self.cfg.update(seats=[dict(ai="p", difficulty="standard"), dict(ai="p", difficulty="moderate")])
        with self.assertRaisesRegex(ValueError, "projectiles"):
            self.make(posture=True, reactions=True)
        base = deepcopy(self.profile.options)
        base["systems"]["projectiles"] = {}
        self.profile = replace(self.profile, options=base)
        self.enterContext(patch.object(converted, "BOOK", digest(base)))
        with self.assertRaisesRegex(ValueError, "posture"):
            self.make(reactions=True)
        with self.assertRaisesRegex(ValueError, "boolean"):
            self.make(posture=True, reactions=1)
        plain = self.make(posture=True)
        plain.advance(1)
        self.assertIn("manager:set-difficulty-parameter", plain.error)
        self.assertNotIn("incoming", base["systems"])

        def fresh():
            return self.make(posture=True, reactions=True)

        battle = fresh()
        self.assertFalse(battle.identity["training_eligible"])
        self.assertFalse(battle.identity["calibrated"])
        self.assertIs(battle.identity["reactions"], True)
        self.assertNotEqual(battle.identity["opening"], plain.identity["opening"])
        battle.advance(4)
        self.assertFalse(battle.error)
        one, two = battle.s.controllers.values()
        self.assertEqual((one.goals[1], two.goals[1]), (3, 2))
        self.assertEqual(one.state.memory["difficulty"], {0: 100, 1: 100})
        self.assertNotIn("difficulty", two.state.memory)
        self.assertFalse(one.approximation_counts)
        self.assertFalse(one.reaction_orders)
        point = freeze_research(battle)
        for target in (self.make(), self.make(posture=True)):
            with self.assertRaisesRegex(ValueError, "do not agree"):
                restore_research(point, target)
            self.assertEqual(target.world.tick, 0)
        restored = restore_research(point, fresh())
        battle.advance(2)
        restored.advance(2)
        self.assertEqual(freeze_research(battle), freeze_research(restored))
        for flag in (False, 1):
            restored.s.controllers[1].support.book["systems"]["incoming"]["reactions"] = flag
            with self.assertRaisesRegex(ValueError, "controller"):
                freeze_research(restored)
        battle.world.systems.incoming.reactions = False
        with self.assertRaisesRegex(ValueError, "world"):
            freeze_research(battle)

    def test_refuse_altered_inputs_and_config_switches(self):
        for name in ("", "custom", None, [], True):
            with self.assertRaises(ValueError):
                self.make(name)
        for option in ("trace", "independent_rally"):
            with self.assertRaises(ValueError):
                self.make(**{option: 1})
        for change in (dict(wildlife=True), dict(wildlife="illustrative"), dict(wildlife=0),
                       dict(mode="arena"), dict(independent_rally=True), dict(book={}), dict(seed=-1)):
            with self.assertRaises(ValueError):
                build_research(dict(self.cfg, **change), self.profile, variant="baseline", scripts=self.scripts)
        tampered = replace(self.profile, options=dict(self.profile.options, stock=[1] * 4))
        with self.assertRaises(ValueError):
            build_research(self.cfg, tampered, variant="combined", scripts=self.scripts)
        with patch.object(self.profile.rules, "label", "not the pinned rules"), self.assertRaises(ValueError):
            self.make()
        with self.assertRaises(ValueError):
            build_research(self.cfg, self.profile, variant="baseline", scripts={"p": replace(self.ai, civ="franks")})

        with self.assertRaisesRegex(ValueError, "catalog"):
            build_research(self.cfg, self.profile, variant="baseline", scripts={"p": replace(self.ai, catalog=Catalog())})

    def test_no_studio_archive_or_branch_interchange(self):
        official = self.studio()
        for name in ("baseline", "combined"):
            battle = self.make(name)
            with self.assertRaises(ValueError):
                scenes.build(battle.s.source, self.profile, scripts=self.scripts)
            with self.assertRaises(ValueError):
                archive.Tape(battle)
            with self.assertRaises(ValueError):
                branch.freeze(battle)
            with self.assertRaises(ValueError):
                branch.restore(freeze_research(battle), official)
            with self.assertRaises(ValueError):
                restore_research(branch.freeze(official), battle)
        point = branch.freeze(official)
        self.assertEqual(branch.freeze(branch.restore(point, self.studio())), point)

    def test_scripted_control_matches_studio_and_trace_includes_setup(self):
        direct, control = self.studio(), self.make()
        self.assertEqual(direct.s.periods, control.s.periods)
        self.assertEqual(direct.s.scripts, control.s.scripts)
        self.assertGreater(len(control.world.events), 0)
        for _ in range(5):
            direct.advance(24)
            control.advance(24)
            self.assertFalse(control.error or direct.error)
            self.assertEqual(_snapshot(direct)[2:], _snapshot(control)[2:])
            self.assertEqual(direct.world.checksum(), control.world.checksum())
        self.assertTrue(summarize(control.world)["reconciliation"]["ok"])

    def test_restore_bound_to_script_settings_trace_and_variant(self):
        battle = self.make("combined", independent_rally=True)
        battle.advance(20)
        point = freeze_research(battle)
        fresh = self.make("combined", independent_rally=True)
        for bad in (replace(point, state="0" * 64), replace(point, tick=19),
                    replace(point, packed=point.packed[:-3]), replace(point, packed=point.packed + b"extra")):
            with self.assertRaises(ValueError):
                restore_research(bad, fresh)
            self.assertEqual(fresh.world.tick, 0)
        for wrong in (self.make("combined"), self.make("navigation", independent_rally=True),
                      self.make("combined", independent_rally=True, trace=False),
                      build_research(self.cfg, self.profile, variant="combined", independent_rally=True,
                                     scripts={"p": replace(self.ai, gather=False)})):
            with self.assertRaises(ValueError):
                restore_research(point, wrong)
        restored = restore_research(point, fresh)
        self.assertEqual(_snapshot(battle), _snapshot(restored))
        battle.advance(40)
        restored.advance(40)
        self.assertEqual(battle.world.tick, 60)
        self.assertEqual(_snapshot(battle), _snapshot(restored))
        self.assertEqual(freeze_research(battle), freeze_research(restored))
        restored.s.source["seed"] = 1
        with self.assertRaises(ValueError):
            freeze_research(restored)

    def test_focus_and_posture_have_distinct_bindings_and_do_not_change_the_profile(self):
        original = deepcopy(self.profile.options)
        points = {}
        for focus in (False, True):
            for posture in (False, True):
                options = dict(script_focus_zero_valid=focus, posture=posture)
                b = self.make(**options)
                self.assertEqual(b.s.controllers[1].support.book.get("script_focus_zero_valid", False), focus)
                self.assertEqual(b.world.systems.posture is not None, posture)
                b.advance(2)
                self.assertFalse(b.error)
                point = freeze_research(b)
                points[focus, posture] = point
                restored = restore_research(point, self.make(**options))
                b.advance(3)
                restored.advance(3)
                self.assertEqual(_snapshot(b), _snapshot(restored))
        self.assertEqual(len({p.binding for p in points.values()}), 4)
        for (focus, posture), point in points.items():
            for f, p in ((not focus, posture), (focus, not posture)):
                other = self.make(script_focus_zero_valid=f, posture=p)
                before = _snapshot(other)
                with self.assertRaises(ValueError):
                    restore_research(point, other)
                self.assertEqual(_snapshot(other), before)
        for name in ("posture", "script_focus_zero_valid"):
            with self.assertRaises(ValueError):
                self.make(**{name: 1})
        self.assertEqual(self.profile.options, original)

    def test_measured_focus_is_separate_from_the_valid_only_experiment(self):
        key = "script_focus_zero_status"
        game = self.make(**{key: True})
        self.assertIs(game.identity[key], True)
        self.assertIs(game.s.scripts[1][key], True)
        self.assertNotIn(key, self.profile.options)
        self.assertFalse(game.identity["training_eligible"])
        game.advance(2)
        point = freeze_research(game)
        for other in (self.make(), self.make(script_focus_zero_valid=True)):
            with self.assertRaisesRegex(ValueError, "do not agree"):
                restore_research(point, other)
            self.assertEqual(other.world.tick, 0)
        fresh = restore_research(point, self.make(**{key: True}))
        for branch in (game, fresh):
            branch.advance(2)
        self.assertEqual(freeze_research(game), freeze_research(fresh))
        with self.assertRaisesRegex(ValueError, "one zero-focus"):
            self.make(script_focus_zero_valid=True, script_focus_zero_status=True)
        fresh.s.controllers[1].support.book[key] = False
        with self.assertRaisesRegex(ValueError, "controller"):
            freeze_research(fresh)

    def test_population_projection_is_per_script_and_bound_to_this_research_case(self):
        flags = {"script_enemy_population": True, "script_seen_unit_count": True}
        source = b"""
        (defrule (true) => (up-get-player-fact 2 30 0 80))
        (defrule (players-population 2 > 0) (players-unit-count 2 == 0) => (set-goal 81 1))
        """
        self.scripts = {"p": replace(self.ai, source=MappingSource({"p": source}))}
        self.cfg["seats"][0]["difficulty"] = "standard"
        game, base = self.make(**flags), self.make()
        for k in (1, 2):
            self.assertEqual(game.world.observe(k), base.world.observe(k))
            self.assertFalse(hasattr(game.world.observe(k), "enemy_population"))
        self.assertFalse(game.identity["training_eligible"])
        self.assertFalse(game.world.observe(1).visible)
        total = game.world.observe(2).pop
        self.assertGreater(total, 0)
        for b in (game, base):
            b.advance(1)
            self.assertFalse(b.error)
        self.assertEqual(base.s.controllers[1].goals[80], 0)
        policy = game.s.controllers[1]
        self.assertEqual((policy.goals[80], policy.goals[81]), (total, 1))
        self.assertEqual(policy._last_population, (1, 0, ((2, total),)))
        self.assertFalse(hasattr(game.s.controllers[2], "_last_population"))
        self.assertEqual(game.world.checksum(), base.world.checksum())
        point = freeze_research(game)
        for key in flags:
            other = self.make(**(flags | {key: False}))
            with self.assertRaisesRegex(ValueError, "do not agree"):
                restore_research(point, other)
            self.assertEqual(other.world.tick, 0)
        fresh = restore_research(point, self.make(**flags))
        for branch in (game, fresh):
            branch.advance(4)
            self.assertFalse(branch.error)
        self.assertEqual(freeze_research(game), freeze_research(fresh))
        policy.support.book["script_enemy_population"] = False
        with self.assertRaisesRegex(ValueError, "controller"):
            freeze_research(game)

    def test_each_script_reads_the_other_seats_total_in_both_directions(self):
        for seat in (1, 2):
            name = f"seat{seat}"
            source = f"(defrule (true) => (up-get-player-fact {3-seat} 30 0 80))".encode()
            self.scripts[name] = replace(self.ai, source=MappingSource({"p": source}))
        self.cfg["seats"] = [dict(ai=f"seat{s}", difficulty="standard") for s in (1, 2)]
        for reverse in (False, True):
            self.cfg["reverse"] = reverse
            game = self.make(script_enemy_population=True)
            # Make the two public fixture populations distinguishable.
            u = next(u for u in game.world.observe(1).own if u.kind == "villager")
            game.world.spawn(1, "villager", u.pos)
            totals = {seat: game.world.observe(seat).pop for seat in (1, 2)}
            self.assertNotEqual(totals[1], totals[2])
            game.advance(1)
            self.assertFalse(game.error)
            for seat, enemy in ((1, 2), (2, 1)):
                ai = game.s.controllers[seat]
                self.assertTrue(game.s.scripts[seat]["script_enemy_population"])
                self.assertEqual(ai._last_population, (seat, 0, ((enemy, totals[enemy]),)))
                self.assertEqual(ai.goals[80], totals[enemy])

    def test_building_guard_is_independent_and_bound_at_restore(self):
        for guard in (False, True):
            options = dict(script_focus_zero_valid=True, building_guard=guard)
            battle = self.make(**options)
            self.assertIsNone(battle.world.systems.posture)
            self.assertEqual("building_guard" in battle.world.systems.modules, guard)
            battle.advance(2)
            point = freeze_research(battle)
            restored = restore_research(point, self.make(**options))
            self.assertEqual(_snapshot(restored), _snapshot(battle))
            other = self.make(script_focus_zero_valid=True, building_guard=not guard)
            before = _snapshot(other)
            with self.assertRaises(ValueError):
                restore_research(point, other)
            self.assertEqual(_snapshot(other), before)
        with self.assertRaises(ValueError):
            self.make(building_guard=1)

    def test_march_and_castle_settings_bind_each_module_controller_and_restore(self):
        basic = dict(posture=True, building_guard=True)
        full = dict(**basic, return_fire=True, castle_retarget=True)
        game = self.make(**full)
        self.assertFalse(game.identity["training_eligible"])
        self.assertFalse(game.identity["calibrated"])
        game.advance(2)
        point = freeze_research(game)
        restored = restore_research(point, self.make(**full))
        for b in (game, restored):
            b.advance(4)
            self.assertFalse(b.error)
        self.assertEqual(freeze_research(game), freeze_research(restored))
        for option, module in (("return_fire", "posture"), ("castle_retarget", "building_guard")):
            self.assertIs(game.identity[option], True)
            self.assertIs(game.s.controllers[1].support.book["systems"][module][option], True)
            self.assertNotIn(module, self.profile.options["systems"])
            with self.assertRaisesRegex(ValueError, "requires"):
                self.make(**{option: True})
            with self.assertRaisesRegex(ValueError, "boolean"):
                self.make(**(full | {option: 1}))
            other = self.make(**(full | {option: False}))
            untouched = _snapshot(other)
            with self.assertRaisesRegex(ValueError, "do not agree"):
                restore_research(point, other)
            self.assertEqual(untouched, _snapshot(other))
            gov = restored.s.controllers[1].support
            gov.book["systems"][module][option] = False
            with self.assertRaisesRegex(ValueError, "controller"):
                freeze_research(restored)
            gov.book["systems"][module][option] = True
            obj = restored.world.systems.modules[module]
            setattr(obj, option, False)
            with self.assertRaisesRegex(ValueError, "combat module"):
                freeze_research(restored)
            setattr(obj, option, True)

    def test_freeze_distinguishes_numeric_and_boolean_combat_settings(self):
        battle = self.make(posture=True, building_guard=True, return_fire=True, castle_retarget=True)
        stores = (battle.world.systems.settings, battle.s.controllers[1].support.book["systems"],
                  battle.s.controllers[2].book["systems"])
        before = freeze_research(battle)
        for key, flag in (("posture", "return_fire"), ("building_guard", "castle_retarget")):
            for index, settings in enumerate(stores):
                with self.subTest(flag=flag, store=index):
                    self.assertIs(settings[key][flag], True)
                    settings[key][flag] = 1
                    try:
                        with self.assertRaisesRegex(ValueError, "combat|controller"):
                            freeze_research(battle)
                    finally:
                        settings[key][flag] = True
        self.assertEqual(freeze_research(battle), before)

    def test_reaction_configuration_is_boolean_in_world_controllers_and_source(self):
        profile = deepcopy(self.profile.options)
        profile["systems"]["projectiles"] = {}
        self.profile = replace(self.profile, options=profile)
        self.enterContext(patch.object(converted, "BOOK", digest(profile)))

        def fresh():
            return self.make(posture=True, reactions=True)

        game = fresh()
        game.advance(2)
        self.assertFalse(game.error)
        point = freeze_research(game)
        stores = {"world": game.world.systems.settings["incoming"],
                  "script": game.s.controllers[1].support.book["systems"]["incoming"],
                  "builtin": game.s.controllers[2].book["systems"]["incoming"],
                  "source": game.s.source["research"], "identity": game._identity}
        for name, settings in stores.items():
            with self.subTest(store=name):
                self.assertIs(settings["reactions"], True)
                settings["reactions"] = 1
                try:
                    with self.assertRaises(ValueError):
                        freeze_research(game)
                finally:
                    settings["reactions"] = True
        self.assertEqual(freeze_research(game), point)
        restored = restore_research(point, fresh())
        for trial in (game, restored):
            trial.advance(4)
        self.assertEqual(freeze_research(game), freeze_research(restored))

    def test_save_during_return_fire_restores_the_observed_handle_and_original_move(self):
        from sim import Order
        from sim.posture import STAND

        self.cfg["terrain"] = "open"

        def fresh():
            return self.make(posture=True, return_fire=True)

        game = fresh()
        w = game.world
        actor = w.spawn(1, "archer", (18.5, 4.5))
        foe = w.spawn(2, "archer", (21.5, 4.5))
        move = Order(actor, "move", point=(32.5, 4.5))
        receipts = w.issue({1: [move], 2: [Order(foe, "stance", STAND)]})
        self.assertEqual([r[2] for r in receipts], ["", ""])
        game.advance(3)
        self.assertFalse(game.error)
        self.assertEqual(w.units[actor].aiming, foe)
        self.assertGreater(w.units[actor].windup, w.tick)
        self.assertFalse(w.counts["move_return_fire"])
        expected = {actor: {w.contact_id(1, foe)}}
        self.assertEqual(w.systems.posture.replies, expected)
        point = freeze_research(game)
        resumed = restore_research(point, fresh())
        self.assertEqual(resumed.world.systems.posture.replies, expected)
        for _ in range(6):
            for b in (game, resumed):
                b.advance(1)
                self.assertFalse(b.error)
                self.assertEqual(b.world.units[actor].order, move)
                self.assertEqual(b.world.commanded[actor], (1, 0))
            self.assertEqual(_snapshot(game), _snapshot(resumed))
        self.assertTrue(any(e["event"] == "move_return_fire" and e["actor"] == actor
                            and e["target"] == foe for e in w.events))
        self.assertEqual(freeze_research(game), freeze_research(resumed))

    def test_changed_controller_cannot_be_frozen_under_the_old_identity(self):
        battle = self.make("combined")
        battle.s.controllers[1].independent_rally = True
        with self.assertRaisesRegex(ValueError, "controller"):
            freeze_research(battle)
        battle.s.controllers[1].independent_rally = False
        battle.s.controllers[2].gather_access = None
        with self.assertRaisesRegex(ValueError, "controller"):
            freeze_research(battle)

    def test_spent_farm_experiments_are_independent_and_bound_to_the_scripted_seat(self):
        keys = ("script_idle_farm_counts", "script_spent_farm_search", "script_farm_site_renewal")
        original = deepcopy(self.profile.options)
        for key in keys:
            with self.subTest(key=key):
                flags = {key: True, "script_focus_zero_valid": True, "independent_rally": True}
                b = self.make(**flags)
                for setting in (*keys, "script_farm_counts"):
                    for book in (b.identity, b.book, b.s.controllers[1].support.book):
                        self.assertIs(book.get(setting, False), setting == key)
                b.advance(12)
                point = freeze_research(b)
                other = self.make(**{**flags, key: False})
                with self.assertRaisesRegex(ValueError, "do not agree"):
                    restore_research(point, other)
                self.assertEqual(other.world.tick, 0)
                copy = restore_research(point, self.make(**flags))
                b.advance(6)
                copy.advance(6)
                self.assertEqual(freeze_research(copy), freeze_research(b))
                copy.s.controllers[1].support.book[key] = False
                with self.assertRaisesRegex(ValueError, "controller"):
                    freeze_research(copy)
                self.assertEqual(self.profile.options, original)

    def test_lumber_site_selection_has_its_own_bound_point(self):
        enabled = dict(script_lumber_builders=True)
        game = self.make(**enabled)
        self.assertTrue(game.identity["script_lumber_builders"])
        self.assertNotIn("script_lumber_builders", self.profile.options)
        game.advance(4)
        point = freeze_research(game)
        with self.assertRaisesRegex(ValueError, "do not agree"):
            restore_research(point, self.make())
        other = restore_research(point, self.make(**enabled))
        for battle in (game, other):
            battle.advance(2)
        self.assertEqual(freeze_research(game), freeze_research(other))
        other.s.controllers[1].support.book["script_lumber_builders"] = False
        with self.assertRaisesRegex(ValueError, "controller"):
            freeze_research(other)

    def test_ceiling_uses_only_recipe_maxima_and_is_bound_to_the_opening(self):
        from sim.match import Match
        from tools.behavior_profile import _gaia_limits

        cfg = Match(teams=(1, 2), terrain="open")
        book = dict(systems={}, sites=[["wood", 1, 2, 100], ["gold", 2, 3, 600],
                                       ["food", 3, 4, 100, "water"]],
                    site_groups=[[(0, 0), (1, 1)], None, None],
                    landscape=dict(forests=dict(groves_per_seat=2, min_size=3, max_size=7),
                                   minerals=dict(gold_clusters=3, stone_per_seat=1, cluster_size=4)))
        caps = dict(_gaia_limits(book, cfg))
        self.assertEqual(caps, {349: 32, 915: 32, 66: 14, 932: 14, 102: 8, 908: 8, 53: 0, 905: 0, 933: 0})
        self.assertNotIn(65, caps)
        self.assertNotIn(905, dict(_gaia_limits(book, replace(cfg, terrain="coast"))))
        self.assertEqual(dict(_gaia_limits(dict(book, landscape={"enabled": False}), cfg))[66], 2)
        self.assertEqual(_gaia_limits(dict(book, systems={"wildlife": {}}), cfg), ())
        self.assertEqual(_gaia_limits(dict(book, wildlife={}), cfg), ())
        game = self.make(script_gaia_counts=True)
        caps = game.s.controllers[1].gaia_limits
        self.assertTrue(caps)
        self.assertEqual(caps, _gaia_limits(game.book, game.s.configuration))
        other = build_research(dict(self.cfg, seed=772), self.profile, variant="baseline",
                               scripts=self.scripts, script_gaia_counts=True)
        self.assertEqual(other.s.controllers[1].gaia_limits, caps)
        self.assertNotEqual(other.world.checksum(), game.world.checksum())
        other.s.controllers[1].gaia_limits = ()
        with self.assertRaisesRegex(ValueError, "controller settings"):
            freeze_research(other)

    def test_group_priority_and_neutral_checks_bind_each_controller_and_point(self):
        opts = dict(script_groups=True, script_priority_defaults=True, script_gaia_counts=True)
        with self.assertRaisesRegex(ValueError, "requires script_groups"):
            self.make(script_priority_defaults=True)
        with self.assertRaisesRegex(ValueError, "script seat"):
            build_research(dict(mode="match", seed=1, seats=[{}, {}]), self.profile, variant="baseline", **opts)
        game = self.make(**opts)
        game.advance(6)
        point = freeze_research(game)
        for key in opts:
            self.assertTrue(game.identity[key])
            self.assertTrue(game.book[key])
            self.assertNotIn(key, self.profile.options)
            with self.assertRaisesRegex(ValueError, "boolean"):
                self.make(**dict(opts, **{key: 1}))
            bad = dict(opts, **{key: False})
            if key == "script_groups":
                bad["script_priority_defaults"] = False
            different = self.make(**bad)
            with self.assertRaisesRegex(ValueError, "do not agree"):
                restore_research(point, different)
            self.assertEqual(different.world.tick, 0)
            modified = self.make(**opts)
            modified.s.controllers[1].support.book[key] = False
            with self.assertRaisesRegex(ValueError, "controller settings"):
                freeze_research(modified)
        other = restore_research(point, self.make(**opts))
        for b in (game, other):
            b.advance(4)
        self.assertEqual(freeze_research(game), freeze_research(other))
        other.s.controllers[1].script_groups = False
        with self.assertRaisesRegex(ValueError, "controller settings"):
            freeze_research(other)

    def test_explored_counts_and_wall_access_are_independent_research_settings(self):
        for key in ("script_explored_counts", "require_wall_access"):
            with self.assertRaisesRegex(ValueError, "boolean"):
                self.make(**{key: 1})
            game = self.make(**{key: True})
            self.assertTrue(game.identity[key])
            game.advance(8)
            point = freeze_research(game)
            other = self.make()
            with self.assertRaisesRegex(ValueError, "do not agree"):
                restore_research(point, other)
            self.assertEqual(other.world.tick, 0)
            copy = restore_research(point, self.make(**{key: True}))
            game.advance(8)
            copy.advance(8)
            self.assertEqual(freeze_research(game), freeze_research(copy))
            if key == "require_wall_access":
                copy.world.construction.require_wall_access = False
            else:
                copy.s.controllers[1].support.book[key] = False
            with self.assertRaisesRegex(ValueError, "settings? changed"):
                freeze_research(copy)

    def test_worker_switches_need_a_real_implementation_and_exact_boolean(self):
        for key, method in (("script_water_move", "_worker_water_move"),
                            ("script_release_intent", "release_selected"),
                            ("script_farm_counts", "visible_spent_farms"),
                            ("script_idle_farm_counts", "idle_farm_count"),
                            ("script_spent_farm_search", "find_spent_farms"),
                            ("script_farm_site_renewal", "exact_farm_site"),
                            ("script_lumber_builders", "local_wood_builders"),
                            ("script_groups", "prepare_groups"),
                            ("script_priority_defaults", "target_priority"),
                            ("script_gaia_counts", "gaia_comparison")):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "boolean"):
                    self.make(**{key: 1})
                with patch.object(Services, method, None, create=True):
                    with self.assertRaisesRegex(ValueError, "does not implement"):
                        self.make(**{key: True})
                self.assertNotIn(key, self.profile.options)
                self.assertNotIn(key, self.make().identity)

    @unittest.skipUnless(hasattr(Services, "release_selected"), "building exit experiment required")
    def test_named_exit_world_and_policy_cannot_cross_restore(self):
        b = self.make(script_release_intent=True)
        self.assertIs(b.identity["script_release_intent"], True)
        self.assertTrue(b.world.construction.passenger_exits)
        self.assertIs(b.s.controllers[1].support.book["systems"]["construction"]["passenger_exits"], True)
        b.advance(8)
        point = freeze_research(b)
        with self.assertRaisesRegex(ValueError, "do not agree"):
            restore_research(point, self.make())
        other = restore_research(point, self.make(script_release_intent=True))
        other.advance(6)
        b.advance(6)
        self.assertEqual(freeze_research(b), freeze_research(other))
        other.world.construction.passenger_exits = False
        with self.assertRaisesRegex(ValueError, "world settings"):
            freeze_research(other)

    @unittest.skipUnless(hasattr(Services, "_worker_water_move") and hasattr(Services, "visible_spent_farms"),
                         "both host experiments required")
    def test_worker_variants_are_bound_per_seat_and_cannot_cross_restore(self):
        kwargs = dict(independent_rally=True, script_water_move=True, script_farm_counts=True)
        original = deepcopy(self.profile.options)
        b = self.make(**kwargs)
        for key in ("script_water_move", "script_farm_counts"):
            self.assertIs(b.identity[key], True)
            self.assertIs(b.book[key], True)
            self.assertIs(b.s.controllers[1].support.book[key], True)
        self.assertEqual(digest(b.book), b.identity["opening"])
        self.assertFalse(b.identity["training_eligible"])
        self.assertFalse(b.identity["calibrated"])
        self.assertEqual(original, self.profile.options)
        b.advance(20)
        point = freeze_research(b)
        for key in kwargs:
            bad = self.make(**{**kwargs, key: False})
            with self.assertRaisesRegex(ValueError, "do not agree"):
                restore_research(point, bad)
            self.assertEqual(bad.world.tick, 0)
        restored = restore_research(point, self.make(**kwargs))
        restored.advance(12)
        b.advance(12)
        self.assertEqual(_snapshot(b), _snapshot(restored))
        self.assertEqual(freeze_research(b), freeze_research(restored))
        restored.s.controllers[1].support.book["script_water_move"] = False
        with self.assertRaisesRegex(ValueError, "controller|inputs"):
            freeze_research(restored)
        self.assertIs(b.s.controllers[1].support.book["script_water_move"], True)
        with self.assertRaisesRegex(ValueError, "at least one script"):
            build_research(dict(self.cfg, seats=[{}, {}]), self.profile,
                           variant="baseline", **kwargs)

    def test_matrix_measures_both_axes(self):
        original = Grid.route
        result = matrix.compare(self.profile)
        self.assertIs(Grid.route, original)
        self.assertTrue(result["ok"], result["checks"])
        self.assertFalse(result["training_eligible"])
        self.assertNotIn("stand-in", json.dumps(result))
        cases = result["cases"]
        self.assertEqual([cases[k]["knights"]["built"]["calls"] for k in VARIANTS], [48, 12, 48, 12])
        self.assertEqual([cases[k]["woods"]["closed"]["deliveries"] for k in VARIANTS], [0, 0, 10, 10])
        self.assertGreater(result["wood_changes"]["combined.closed"]["delivered"], 0)
        cases["combined"]["woods"]["gap"]["delivered"] += 1
        cases["navigation"]["knights"]["first_difference"] = 1
        bad = dict(matrix._checks(cases))
        self.assertFalse(bad["combined.gap.unchanged"])
        self.assertFalse(bad["navigation.construction"])


@unittest.skipUnless(os.getenv("AOE2_PROFILE_DIR"), "needs a local verified live-v1 directory")
class LiveBehaviorProfile(unittest.TestCase):
    def setUp(self):
        self.pair = converted.load("match", Path(os.environ["AOE2_PROFILE_DIR"]))

    def test_real_matrix(self):
        result = matrix.compare(self.pair)
        self.assertTrue(result["ok"], result["checks"])
        cases = result["cases"]
        self.assertEqual([cases[k]["woods"]["open"]["deliveries"] for k in VARIANTS], [14, 13, 14, 13])
        self.assertEqual(result["wood_changes"]["navigation.open"]["first_position_difference"], 21)
        self.assertEqual(cases["combined"]["woods"]["open"]["follow_up_ticks"], [603])
        for case in cases.values():
            self.assertEqual(case["identity"]["base_opening"], converted.BOOK)
            self.assertEqual(case["woods"]["open"]["delivered_after_1s"], 140)
            for row in case["woods"].values():
                self.assertEqual(row["collected"], row["delivered"] + row["held"])

    @unittest.skipUnless(os.getenv("AOE2_STUDIO_AI"), "needs a local Immortal registry")
    def test_immortal_control_and_forks(self):
        scripts = registry(Path(os.environ["AOE2_STUDIO_AI"]), *converted.script_catalog(self.pair))
        if "immortal" not in scripts:
            self.skipTest("no registered immortal package")
        cfg = dict(mode="match", seed=771, limit_s=5400,
                   seats=[dict(ai="immortal", civ="franks", difficulty="extreme") for _ in range(2)])
        direct = Battle(scenes.build(cfg, self.pair, scripts=scripts))
        direct.advance(120)
        self.assertEqual(direct.world.tick, 120, direct.error)
        for name in VARIANTS:
            with self.subTest(variant=name):
                battle = build_research(cfg, self.pair, scripts=scripts, variant=name)
                battle.advance(40)
                copy = restore_research(freeze_research(battle), build_research(
                    cfg, self.pair, scripts=scripts, variant=name))
                battle.advance(80)
                copy.advance(80)
                self.assertEqual(battle.world.tick, 120, battle.error)
                self.assertEqual(_snapshot(battle), _snapshot(copy))
                self.assertTrue(summarize(battle.world)["reconciliation"]["ok"])
                if name == "baseline":
                    self.assertEqual(direct.world.checksum(), battle.world.checksum())
                    self.assertEqual(_snapshot(direct)[2:], _snapshot(battle)[2:])
