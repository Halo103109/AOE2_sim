"""Offline session diffing, minimal prefix extraction, integrity and CLI checks."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Grid, Order, Rules, Slot, World
from sim import arena, match
from sim.reproduce import compare, prefix, trim
from sim.session import Limits, ReplayError, Session
from sim.session.codec import digest

ROOT = Path(__file__).resolve().parents[2]


def duel(*, hidden=False, limit_s=24, hz=4, seed=187):
    data = dict(
        schema="sim.scenario.v1",
        map=dict(width=48, height=24),
        seed=seed,
        slots=[dict(id=2), dict(id=7)],
        hz=hz,
        limit_s=limit_s,
        victory="sandbox",
        units=[
            dict(label="ours", kind="knight", owner=2, pos=[8.5, 8.5], hp=100),
            dict(label="theirs", kind="knight", owner=7, pos=[12.5, 8.5], hp=100),
        ],
        nodes=[dict(label="near", kind="wood", pos=[10, 7], amount=100)],
    )
    if hidden:
        data["units"].insert(0, dict(label="hidden", owner=7, kind="barracks", pos=[40.5, 18.5]))
    return data


def mutate(game, change):
    wrapper = json.loads(game.dumps())
    body = wrapper["payload"]
    change(body)
    wrapper["sha256"] = digest(body)
    return json.dumps(wrapper)


def custom_rules(label="repro-test", knight_hp=93):
    data = Rules.load().export()
    data["label"] = label
    data["types"]["knight"]["hp"] = knight_hp
    data["civilizations"] = {
        "north": dict(label="北地", disabled=["pikeman"], rates={"wood": 1.1}, housing=5,
                      effects=[dict(targets=["villager"], multiply={"hp": 1.2})]),
    }
    return Rules.from_dict(data)


class MatchAndPrefixTests(unittest.TestCase):
    def test_real_multiseat_match_fork_override_and_minimal_repro(self):
        rules = custom_rules()
        cfg = match.Match(
            teams=(8, 4, 8),
            strategies=("rush", "balanced", "boom"),
            terrain="coast",
            limit_s=90,
            hz=2,
            interval=3,
            civs=("north", "", "north"),
            ages=(2, 2, 2),
        )
        base = Session.match(cfg, manual=[1, 3], seed=61, rules=rules)
        for _ in range(2):
            base.step({1: [], 3: []})

        alt = base.fork()
        # Turn 3: seat 3 issues a manual move override while seat 1 and native seat 2 match.
        worker3 = next(u for u in alt.observe(3).own if u.kind == "villager")
        base.step({1: [], 3: []})
        alt.step({1: [], 3: [Order(worker3.id, "move", point=(worker3.pos[0] + 2.0, worker3.pos[1]))]})
        for _ in range(2):
            base.step({1: [], 3: []})
            alt.step({1: [], 3: []})

        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            fork_p, left_p, right_p = folder / "fork.json", folder / "left.json", folder / "right.json"
            diff = compare(base, alt, fork_out=fork_p, left_out=left_p, right_out=right_p)
            self.assertFalse(diff["same"])
            self.assertEqual(diff["common_turns"], 2)
            self.assertEqual(diff["minimal_turns"], {"left": 3, "right": 3})
            first = diff["first"]
            self.assertEqual(first["scope"], "turn")
            self.assertEqual(first["kind"], "orders")
            self.assertEqual(first["turn"], 3)
            self.assertEqual(first["tick"], 12)
            self.assertEqual(first["seat"], 3)
            self.assertEqual(first["seats"], [3])
            self.assertTrue(first["left_is_external"])
            self.assertTrue(first["right_is_external"])
            self.assertEqual(diff["saved"]["fork"]["turns"], 2)
            self.assertEqual(diff["saved"]["left"]["turns"], 3)
            self.assertEqual(diff["saved"]["right"]["turns"], 3)
            # Re-comparing the saved minimal counterexamples reproduces the exact first divergence.
            repro = compare(left_p, right_p)
            self.assertFalse(repro["same"])
            self.assertEqual(repro["first"], first)
            self.assertEqual(repro["left"]["turns"], 3)
            self.assertEqual(repro["right"]["turns"], 3)
            # Fork file is an exact prefix of both minimal counterexamples and keeps custom rules.
            with patch.object(Rules, "load", side_effect=AssertionError("read external profile")):
                loaded_fork = Session.load(fork_p, expected=diff["saved"]["fork"]["sha256"])
            self.assertEqual(loaded_fork.turn.index, 2)
            self.assertEqual(loaded_fork.external, (1, 3))
            self.assertEqual(loaded_fork.observe(1).civ, "north")
            prefix_cmp = compare(fork_p, left_p)
            self.assertEqual(prefix_cmp["first"]["scope"], "length")
            self.assertEqual(prefix_cmp["common_turns"], 2)

    def test_turn_by_turn_prefix_preserves_initial_rules_and_dynamic_external_handoff(self):
        rules = custom_rules(label="handoff-rules", knight_hp=88)
        cfg = match.Match(teams=(1, 2, 1), strategies=("rush", "boom", "balanced"),
                          limit_s=60, hz=2, interval=2, civs=("north", "", ""))
        game = Session.match(cfg, manual=[1], seed=19, rules=rules)
        game.step({1: []})                 # turn 1: external = [1]
        game.control(manual=[1, 3])
        game.step({1: [], 3: []})          # turn 2: external = [1, 3]
        game.control(manual=[2])
        game.step({2: []})                 # turn 3: external = [2]
        game.control(manual=())            # final:  external = []

        raw = game.dumps()
        expected_externals = [(1,), (1, 3), (2,), ()]
        digests = set()
        with patch.object(Rules, "load", side_effect=AssertionError("read external profile")):
            for at, ext in enumerate(expected_externals):
                short = trim(raw, at, expected=game.checksum)
                summary = prefix(raw, at, expected=game.checksum)
                self.assertEqual(short.turn.index, at)
                self.assertEqual(short.external, ext)
                self.assertEqual(summary["external"], list(ext))
                self.assertEqual(summary["sha256"], short.checksum)
                self.assertEqual(summary["source_sha256"], game.checksum)
                self.assertEqual(summary["rules_fingerprint"], rules.fingerprint)
                self.assertEqual(short.observe(1).civ, "north")
                digests.add(short.checksum)
                roundtrip = Session.loads(short.dumps(), expected=short.checksum)
                self.assertEqual(roundtrip.dumps(), short.dumps())
        self.assertEqual(len(digests), 4)
        self.assertEqual(trim(raw, 3).checksum, game.checksum)

    def test_identical_sessions_across_match_arena_and_scenario(self):
        cases = [
            Session.match(match.Match(teams=(1, 2), limit_s=30, hz=2, interval=2), seed=7),
            Session.arena(arena.Arena(arena.Army("knight:2"), arena.Army("pikeman:2"),
                                      distance=6, limit_s=20), seed=11),
            Session.scenario(duel(), manual=[2, 7]),
        ]
        for game in cases:
            with self.subTest(seats=game.seats):
                game.step({k: [] for k in game.required})
                game.step({k: [] for k in game.required})
                diff = compare(game.dumps(), game.dumps(),
                               expected_left=game.checksum, expected_right=game.checksum)
                self.assertTrue(diff["same"])
                self.assertIsNone(diff["first"])
                self.assertFalse(diff["reconverged"])
                self.assertEqual(diff["common_turns"], 2)
                self.assertEqual(diff["minimal_turns"], {"left": 2, "right": 2})


class DivergenceAndReconvergenceTests(unittest.TestCase):
    def test_midway_divergence_then_full_checkpoint_reconvergence(self):
        a = Session.scenario(duel(), manual=[2, 7])
        b = a.fork()
        knight_a = a.observe(2).own[0].id
        knight_b = b.observe(2).own[0].id
        # Turn 1 differs: guard vs idle (different orders, observations, events, state).
        a.step({2: [Order(knight_a, "guard")], 7: []})
        b.step({2: [Order(knight_b, "idle")], 7: []})
        # Turn 2 reconverges: both issue idle -> identical tick, state, observations, and events!
        a.step({2: [Order(knight_a, "idle")], 7: []})
        b.step({2: [Order(knight_b, "idle")], 7: []})
        a_doc = json.loads(a.dumps())["payload"]
        b_doc = json.loads(b.dumps())["payload"]
        self.assertEqual(a_doc["frames"][-1]["checkpoint"], b_doc["frames"][-1]["checkpoint"])

        diff = compare(a, b)
        self.assertFalse(diff["same"])
        self.assertEqual(diff["common_turns"], 0)
        self.assertEqual(diff["first"]["scope"], "turn")
        self.assertEqual(diff["first"]["kind"], "orders")
        self.assertEqual(diff["first"]["turn"], 1)
        self.assertEqual(diff["first"]["tick"], 0)
        self.assertEqual(diff["first"]["seat"], 2)
        self.assertTrue(diff["reconverged"])
        self.assertEqual(diff["reconverged_at"],
                         dict(tick=8, left_turn=2, right_turn=2, events_same=True))

    def test_different_step_lengths_reconverging_and_diverging(self):
        # Reconverging step lengths: [2, 2] vs [4] on idle scenario reach identical state at tick 4.
        a = Session.scenario(duel(), manual=[2, 7])
        b = a.fork()
        a.step({2: [], 7: []}, ticks=2)
        a.step({2: [], 7: []}, ticks=2)
        b.step({2: [], 7: []}, ticks=4)

        diff = compare(a, b)
        self.assertFalse(diff["same"])
        self.assertEqual(diff["common_turns"], 0)
        self.assertEqual(diff["first"]["kind"], "ticks")
        self.assertEqual(diff["first"]["turn"], 1)
        self.assertEqual(diff["first"]["tick"], 0)
        self.assertEqual((diff["first"]["left_ticks"], diff["first"]["right_ticks"]), (2, 4))
        self.assertTrue(diff["reconverged"])
        self.assertEqual(diff["reconverged_at"]["tick"], 4)
        self.assertEqual((diff["reconverged_at"]["left_turn"], diff["reconverged_at"]["right_turn"]), (2, 1))

        # Diverging step lengths in arena with native policies deciding at different cadences.
        ar_a = Session.arena(dict(left="knight:2", right="pikeman:3", distance=5, limit_s=20), seed=5)
        ar_b = ar_a.fork()
        ar_a.step(ticks=2)
        ar_a.step(ticks=2)
        ar_b.step(ticks=4)
        diff_ar = compare(ar_a, ar_b)
        self.assertFalse(diff_ar["same"])
        self.assertEqual(diff_ar["first"]["kind"], "ticks")
        self.assertEqual(diff_ar["first"]["turn"], 1)

    def test_distinguishes_setup_mismatches_start_categories(self):
        base_cfg = match.Match(teams=(1, 2), strategies=("rush", "boom"),
                               spacing=25, limit_s=40, hz=2, interval=2)
        base = Session.match(base_cfg, seed=10)
        base.step()

        # Seed mismatch
        diff_seed = compare(base, Session.match(base_cfg, seed=11))
        self.assertEqual(diff_seed["first"]["scope"], "start")
        self.assertEqual(diff_seed["first"]["kind"], "seed")
        self.assertEqual(diff_seed["first"]["categories"], ["seed"])
        self.assertEqual((diff_seed["first"]["left_seed"], diff_seed["first"]["right_seed"]), (10, 11))
        self.assertIsNone(diff_seed["common_turns"])

        # Time limit (limit_s) mismatch
        diff_limit = compare(base, Session.match(match.Match(teams=(1, 2), strategies=("rush", "boom"),
                                                             spacing=25, limit_s=60, hz=2, interval=2), seed=10))
        self.assertEqual(diff_limit["first"]["kind"], "limit")
        self.assertEqual(diff_limit["first"]["categories"], ["limit"])
        self.assertEqual((diff_limit["first"]["left_limit_s"], diff_limit["first"]["right_limit_s"]), (40, 60))

        # Rules mismatch
        diff_rules = compare(base, Session.match(base_cfg, seed=10, rules=custom_rules()))
        self.assertEqual(diff_rules["first"]["kind"], "rules")
        self.assertEqual(diff_rules["first"]["categories"], ["rules"])
        self.assertNotEqual(diff_rules["first"]["left_rules_fingerprint"],
                            diff_rules["first"]["right_rules_fingerprint"])

        # Tick rate (hz) mismatch
        diff_hz = compare(base, Session.match(match.Match(teams=(1, 2), strategies=("rush", "boom"),
                                                          spacing=25, limit_s=40, hz=4, interval=2), seed=10))
        self.assertEqual(diff_hz["first"]["kind"], "hz")
        self.assertEqual((diff_hz["first"]["left_hz"], diff_hz["first"]["right_hz"]), (2, 4))

        # Decision interval mismatch
        diff_interval = compare(base, Session.match(base_cfg, seed=10, interval=1))
        self.assertEqual(diff_interval["first"]["kind"], "interval")
        self.assertEqual((diff_interval["first"]["left_interval"], diff_interval["first"]["right_interval"]), (2, 1))

        # Reverse orientation mismatch
        diff_rev = compare(base, Session.match(base_cfg, seed=10, reverse=True))
        self.assertEqual(diff_rev["first"]["kind"], "reverse")
        self.assertEqual((diff_rev["first"]["left_reverse"], diff_rev["first"]["right_reverse"]), (False, True))

        # Opening book mismatch
        alt_book = match.openings()
        alt_book["site_variation"] = 0.03125
        diff_book = compare(base, Session.match(base_cfg, seed=10, book=alt_book))
        self.assertEqual(diff_book["first"]["kind"], "book")

        # Scenario config mismatch (terrain / units)
        diff_scen = compare(base, Session.match(match.Match(teams=(1, 2), strategies=("rush", "boom"),
                                                            terrain="coast", spacing=25, limit_s=40,
                                                            hz=2, interval=2), seed=10))
        self.assertEqual(diff_scen["first"]["kind"], "scenario")
        self.assertIn("start.config.terrain", diff_scen["first"]["fields"])

        # Scenario embedded seed mismatch stays categorized strictly as seed
        diff_sc_seed = compare(Session.scenario(duel(seed=1)), Session.scenario(duel(seed=2)))
        self.assertEqual(diff_sc_seed["first"]["categories"], ["seed"])

        # Mode mismatch
        diff_mode = compare(base, Session.scenario(duel()))
        self.assertEqual(diff_mode["first"]["kind"], "mode")
        self.assertEqual((diff_mode["first"]["left_mode"], diff_mode["first"]["right_mode"]), ("match", "scenario"))

    def test_external_only_and_final_external_and_length_mismatches(self):
        # Turn-level external-only difference (same orders [], different ownership)
        ar_native = Session.arena(dict(left="knight:1", right="knight:1", distance=20), manual=(), seed=3)
        ar_manual = Session.arena(dict(left="knight:1", right="knight:1", distance=20), manual=[1], seed=3)
        ar_native.step()
        # Supply the exact same order list native seat 1 issued!
        native_orders = list(ar_native.frame(1).orders)
        ar_manual.step({1: native_orders})
        diff_ext = compare(ar_native, ar_manual)
        self.assertFalse(diff_ext["same"])
        self.assertEqual(diff_ext["first"]["scope"], "turn")
        self.assertEqual(diff_ext["first"]["kind"], "external")
        self.assertEqual(diff_ext["first"]["turn"], 1)
        self.assertEqual(diff_ext["first"]["seat"], 1)

        # Final external difference with identical frames
        a = Session.scenario(duel(), manual=[2, 7])
        a.step({2: [], 7: []})
        b = a.fork(manual=[2])
        diff_final = compare(a, b)
        self.assertFalse(diff_final["same"])
        self.assertEqual(diff_final["first"]["scope"], "final")
        self.assertEqual(diff_final["first"]["kind"], "external")
        self.assertEqual(diff_final["first"]["seat"], 7)
        self.assertEqual(diff_final["common_turns"], 1)

        # Length difference (prefix vs longer recording)
        c = a.fork()
        c.step({2: [], 7: []})
        diff_len = compare(a, c)
        self.assertFalse(diff_len["same"])
        self.assertEqual(diff_len["first"]["scope"], "length")
        self.assertEqual(diff_len["first"]["kind"], "length")
        self.assertEqual(diff_len["common_turns"], 1)
        self.assertEqual(diff_len["minimal_turns"], {"left": 1, "right": 2})

    def test_backend_factory_divergences_in_initial_receipts_observation_events_and_state(self):
        def make_factory(*, seat5_hp=100):
            def factory(config, *, seed, rules, reverse):
                w = World(Grid.plain(48, 24), [Slot(2, stock=(500, 500, 500, 500)), Slot(5)],
                          rules=rules, seed=seed, trace=True)
                w.spawn(2, "villager", (8.5, 8.5))
                w.spawn(5, "knight", (40.5, 18.5), hp=seat5_hp)
                return w, {}
            return factory

        f_left = {"probe-v1": make_factory()}
        # 1) Initial observation divergence on seat 5 only
        f_init_obs = {"probe-v1": make_factory(seat5_hp=70)}
        s1 = Session.create("probe-v1", {}, factories=f_left)
        s2 = Session.create("probe-v1", {}, factories=f_init_obs)
        diff_init = compare(s1, s2, factories=f_left, right_factories=f_init_obs)
        self.assertEqual(diff_init["first"]["scope"], "initial")
        self.assertEqual(diff_init["first"]["kind"], "observation")
        self.assertEqual(diff_init["first"]["seat"], 5)
        self.assertEqual(diff_init["first"]["seats"], [5])

        # 2) Turn-level backend divergences with identical start, initial, and orders
        class ReceiptVariantWorld(World):
            def advance(self, intents, *, until):
                raw = super().advance(intents, until=until)
                return [(s, a, "occupied" if (s == 2 and not r) else r) for s, a, r in raw]

        class ObsVariantWorld(World):
            def observe(self, owner):
                view = super().observe(owner)
                if self.tick > 0 and owner == 5:
                    return replace(view, pop_cap=view.pop_cap + 1)
                return view

        class EventsVariantWorld(World):
            def advance(self, intents, *, until):
                raw = super().advance(intents, until=until)
                self.events.append({"tick": self.tick, "type": "diagnostic"})
                return raw

        class StateVariantWorld(World):
            def checksum(self):
                base_sum = super().checksum()
                return base_sum if self.tick == 0 else digest((base_sum, "backend-b"))

        def variant_factory(world_cls):
            def factory(config, *, seed, rules, reverse):
                w = world_cls(Grid.plain(48, 24), [Slot(2), Slot(5)], rules=rules, seed=seed, trace=True)
                w.spawn(2, "knight", (8.5, 8.5))
                w.spawn(5, "knight", (40.5, 18.5))
                return w, {}
            return factory

        fa = {"v-v1": variant_factory(World)}
        fb_rcpt = {"v-v1": variant_factory(ReceiptVariantWorld)}
        fb_obs = {"v-v1": variant_factory(ObsVariantWorld)}
        fb_evt = {"v-v1": variant_factory(EventsVariantWorld)}
        fb_state = {"v-v1": variant_factory(StateVariantWorld)}

        sa = Session.create("v-v1", {}, factories=fa)
        order2 = [Order(sa.observe(2).own[0].id, "guard")]
        sa.step({2: order2, 5: []})

        sb_rcpt = Session.create("v-v1", {}, factories=fb_rcpt)
        sb_rcpt.step({2: order2, 5: []})
        diff_rcpt = compare(sa, sb_rcpt, factories=fa, right_factories=fb_rcpt)
        self.assertEqual(diff_rcpt["first"]["scope"], "turn")
        self.assertEqual(diff_rcpt["first"]["kind"], "receipts")
        self.assertEqual(diff_rcpt["first"]["turn"], 1)
        self.assertEqual(diff_rcpt["first"]["tick"], 0)
        self.assertEqual(diff_rcpt["first"]["seat"], 2)
        self.assertNotIn("occupied", json.dumps(diff_rcpt))

        sb_obs = Session.create("v-v1", {}, factories=fb_obs)
        sb_obs.step({2: order2, 5: []})
        diff_obs = compare(sa, sb_obs, factories=fa, right_factories=fb_obs)
        self.assertEqual(diff_obs["first"]["scope"], "turn")
        self.assertEqual(diff_obs["first"]["kind"], "observation")
        self.assertEqual(diff_obs["first"]["turn"], 1)
        self.assertEqual(diff_obs["first"]["tick"], 4)
        self.assertEqual(diff_obs["first"]["seat"], 5)

        sb_evt = Session.create("v-v1", {}, factories=fb_evt)
        sb_evt.step({2: order2, 5: []})
        diff_evt = compare(sa, sb_evt, factories=fa, right_factories=fb_evt)
        self.assertEqual(diff_evt["first"]["scope"], "turn")
        self.assertEqual(diff_evt["first"]["kind"], "events")
        self.assertEqual(diff_evt["first"]["turn"], 1)
        self.assertEqual(diff_evt["first"]["tick"], 4)
        self.assertIsNone(diff_evt["first"]["seat"])

        sb_state = Session.create("v-v1", {}, factories=fb_state)
        sb_state.step({2: order2, 5: []})
        diff_state = compare(sa, sb_state, factories=fa, right_factories=fb_state)
        self.assertEqual(diff_state["first"]["scope"], "turn")
        self.assertEqual(diff_state["first"]["kind"], "state")
        self.assertEqual(diff_state["first"]["turn"], 1)
        self.assertEqual(diff_state["first"]["tick"], 4)
        self.assertIsNone(diff_state["first"]["seat"])


class SecurityIntegrityAndCLITests(unittest.TestCase):
    def invoke(self, *args, expected_code=0):
        result = subprocess.run(
            [sys.executable, "-E", "-B", "-S", "-m", "sim.reproduce", *args],
            cwd=ROOT,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, expected_code, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def test_corrupted_tail_is_rejected_and_never_accepted_as_valid_prefix(self):
        game = Session.arena(dict(left="knight:2", right="pikeman:2", distance=6, limit_s=30),
                             manual=[1], seed=43)
        for _ in range(3):
            game.step({1: []})
        # Tamper turn 3 checkpoint while keeping turns 1-2 intact and recomputing transport sha256.
        bad_tail = mutate(game, lambda b: b["frames"][-1]["checkpoint"].update(state="tampered"))
        with self.assertRaises(ReplayError):
            trim(bad_tail, at=1)
        with self.assertRaises(ReplayError):
            prefix(bad_tail, at=1)
        with self.assertRaises(ReplayError):
            compare(game.dumps(), bad_tail)
        # Invalid cursor types/ranges also fail with ReplayError.
        for bad_at in (-1, 4, True):
            with self.assertRaises(ReplayError):
                trim(game.dumps(), at=bad_at)

    def test_budgets_embedded_paths_and_code_modes_are_rejected(self):
        game = Session.arena(dict(left="knight:2", right="pikeman:2", distance=6, limit_s=30),
                             manual=[1], seed=43)
        game.step({1: []})
        game.step({1: []})
        raw = game.dumps()

        for limits in (Limits(bytes=250), Limits(frames=1), Limits(ticks=2), Limits(cells=16)):
            with self.subTest(limits=limits):
                with self.assertRaises(ReplayError):
                    compare(raw, raw, limits=limits)
                with self.assertRaises(ReplayError):
                    prefix(raw, at=0, limits=limits)

        # Embedded path strings in start.config/rules/book must never open files.
        for field in ("config", "rules", "book"):
            tampered = mutate(game, lambda b: b["start"].update({field: "/etc/passwd"}))
            with patch.object(Path, "open", side_effect=AssertionError("unexpected file open")):
                with self.assertRaises(ReplayError):
                    compare(raw, tampered)
                with self.assertRaises(ReplayError):
                    prefix(tampered, at=0)

        # Arbitrary string input is treated as JSON, never opened as a file path.
        with patch.object(Path, "open", side_effect=AssertionError("unexpected file open")):
            with self.assertRaises(ReplayError):
                prefix("sim/examples/shore.json", at=0)

        # Arbitrary module/code-like mode is rejected without executing anything.
        code_mode = mutate(game, lambda b: b["start"].update(mode="os.system"))
        with self.assertRaisesRegex(ReplayError, "unknown game factory"):
            compare(raw, code_mode)

        # Bad transport digest or expected mismatch fails.
        with self.assertRaises(ReplayError):
            compare(raw, raw, expected_left="wrong")
        with self.assertRaises(ReplayError):
            compare(raw, raw.replace(b'"ticks":4', b'"ticks":5'))

    def test_cli_compare_prefix_no_overwrite_and_no_private_paths(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            a = Session.arena(dict(left="knight:2", right="pikeman:3", distance=6, limit_s=30),
                              manual=[1], seed=77)
            a.step({1: []})
            b = a.fork()
            a.step({1: []})
            b.step({1: [Order(b.observe(1).own[0].id, "guard")]})
            a.step({1: []})
            b.step({1: []})

            p_a, p_b = folder / "secret_a.json", folder / "secret_b.json"
            sha_a, sha_b = a.save(p_a), b.save(p_b)

            # 1) Identical compare -> exit 0, no files created, no private paths leaked.
            res_eq = self.invoke("compare", str(p_a), str(p_a), "--expected-left", sha_a, expected_code=0)
            eq_doc = json.loads(res_eq.stdout)
            self.assertTrue(eq_doc["same"])
            self.assertNotIn(str(folder), res_eq.stdout)
            self.assertNotIn("secret_a.json", res_eq.stdout)

            # 2) Divergent compare with explicit output files -> exit 1, writes fork + minimal pair + report.
            fork_p, min_a, min_b, rep_p = (folder / n for n in ("fork.json", "min_a.json", "min_b.json", "rep.json"))
            res_diff = self.invoke(
                "compare", str(p_a), str(p_b),
                "--expected-left", sha_a, "--expected-right", sha_b,
                "--fork-out", str(fork_p), "--left-out", str(min_a),
                "--right-out", str(min_b), "--output", str(rep_p),
                expected_code=1,
            )
            diff_doc = json.loads(res_diff.stdout)
            self.assertEqual(diff_doc, json.loads(rep_p.read_text(encoding="utf8")))
            self.assertEqual(diff_doc["first"]["turn"], 2)
            self.assertEqual(diff_doc["first"]["seat"], 1)
            self.assertEqual(diff_doc["first"]["kind"], "orders")
            self.assertNotIn(str(folder), res_diff.stdout)
            self.assertNotIn("secret_a.json", res_diff.stdout)
            self.assertTrue(fork_p.is_file() and min_a.is_file() and min_b.is_file())

            # 3) Refuses to overwrite existing output files (exit 2) and leaves original untouched.
            orig_fork = fork_p.read_bytes()
            self.invoke("compare", str(p_a), str(p_b), "--fork-out", str(fork_p), expected_code=2)
            self.assertEqual(fork_p.read_bytes(), orig_fork)
            # Also rejects duplicate output targets before writing anything.
            dup_p = folder / "dup.json"
            self.invoke("compare", str(p_a), str(p_b), "--left-out", str(dup_p), "--right-out", str(dup_p),
                        expected_code=2)
            self.assertFalse(dup_p.exists())

            # 4) Prefix CLI: without --output writes nothing; with --output creates new file, never overwrites.
            res_pre = self.invoke("prefix", str(p_a), "--at", "1", "--expected", sha_a, expected_code=0)
            pre_doc = json.loads(res_pre.stdout)
            self.assertEqual(pre_doc["turn"]["index"], 1)
            self.assertNotIn(str(folder), res_pre.stdout)

            pre_out = folder / "prefix1.json"
            self.invoke("prefix", str(p_a), "--at", "1", "--output", str(pre_out), expected_code=0)
            self.assertEqual(Session.load(pre_out, expected=pre_doc["sha256"]).turn.index, 1)
            self.invoke("prefix", str(p_a), "--at", "1", "--output", str(pre_out), expected_code=2)

            # 5) Start-divergent recordings reject --fork-out before writing any files.
            c = Session.arena(dict(left="knight:2", right="pikeman:3", distance=6, limit_s=30),
                              manual=[1], seed=78)
            p_c = folder / "c.json"
            c.save(p_c)
            no_fork, no_left = folder / "no_fork.json", folder / "no_left.json"
            self.invoke("compare", str(p_a), str(p_c), "--fork-out", str(no_fork),
                        "--left-out", str(no_left), expected_code=2)
            self.assertFalse(no_fork.exists())
            self.assertFalse(no_left.exists())

            # 6) Corrupted archive fails cleanly with exit 2 and writes nothing.
            bad_p, bad_out = folder / "bad.json", folder / "bad_out.json"
            bad_p.write_text(mutate(a, lambda b: b["frames"][-1]["checkpoint"].update(events="bad")),
                             encoding="utf8")
            self.invoke("prefix", str(bad_p), "--at", "1", "--output", str(bad_out), expected_code=2)
            self.assertFalse(bad_out.exists())


if __name__ == "__main__":
    unittest.main()
