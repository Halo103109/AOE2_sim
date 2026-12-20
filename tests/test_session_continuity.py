"""Continuity checks for multi-seat manual takeover in regular matches and standalone battles."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Order
from sim.arena import Arena, Army
from sim.armies import session_factory
from sim.match import Match, openings
from sim.session import Session


def _by_kind(session: Session, seat: int, kind: str) -> list:
    return [u for u in session.observe(seat).own if u.kind == kind]


class SessionContinuityTests(unittest.TestCase):
    def test_match_2v1_islands_takeover_transport_queues_cargo_research_replay_and_fork(self):
        """3-seat 2v1 islands match: mid-game takeover, mixed batches/rejections,
        embarked cross-sea transport, in-flight production/cargo/research, save/load,
        seat frame replay parity, and non-polluting fork/rewind divergence.
        """
        book = openings()
        book["islands"] = {
            "half_width": 11,
            "depth": 15,
            "shore_distance": 4,
            "north_water": 1,
            "south_water": 7,
            "edge_water": 1,
        }
        cfg = Match(
            teams=(1, 1, 2),
            strategies=("rush", "balanced", "boom"),
            terrain="islands",
            spacing=25,
            limit_s=600,
            hz=2,
            interval=3,
            ages=(2, 2, 2),
            stock=(1200, 1200, 600, 300),
        )
        game = Session.match(cfg, seed=71, book=book)
        self.assertEqual(game.seats, (1, 2, 3))
        self.assertEqual(game.required, ())
        recorded = {s: [game.frame(s)] for s in game.seats}

        def advance(batch=None, *, ticks=None):
            step = game.step(batch, ticks=ticks)
            for s in game.seats:
                recorded[s].append(game.frame(s))
            return step

        # 1. Run native IslandGovernor opening for all 3 seats.
        for _ in range(3):
            advance()

        # 2. Mid-game multi-seat takeover: seat 1 (2v1 ally) + seat 3 (solo rival);
        #    seat 2 continues under native IslandGovernor.
        game.control(manual=[1, 3])
        self.assertEqual(game.required, (1, 3))

        v1_workers = _by_kind(game, 1, "villager")
        v1_tc = _by_kind(game, 1, "town_center")[0]
        v1_scout = _by_kind(game, 1, "scout")[0]
        v3_workers = _by_kind(game, 3, "villager")
        v3_tc = _by_kind(game, 3, "town_center")[0]
        v3_scout = _by_kind(game, 3, "scout")[0]

        # Wire-level invalid batches must leave session state untouched.
        before_bad = game.checksum
        for invalid in (
            {1: []},
            {1: [], 2: [], 3: []},
            {1: [Order(v3_scout.id, "idle")], 3: []},
        ):
            with self.assertRaises(ValueError):
                game.step(invalid)
            self.assertEqual(game.checksum, before_bad)

        # 3. Simultaneous per-seat batches with gameplay rejections (reversed key order).
        shore_y = next(y for y, row in enumerate(game.terrain) if y > 5 and row[12] == "~")
        advance(
            {
                3: [
                    Order(v3_workers[2].id, "build", point=(57.5, 12.5), item="smith"),
                    Order(v3_tc.id, "research", item="feudal"),
                    Order(v3_scout.id, "move", point=(57.5, shore_y - 0.5)),
                ],
                1: [
                    Order(v1_workers[1].id, "move", point=(12.5, shore_y - 0.5)),
                    Order(v1_workers[2].id, "build", point=(16.5, 12.5), item="smith"),
                    Order(v1_tc.id, "research", item="imperial"),
                    Order(v1_scout.id, "idle"),
                    Order(v1_scout.id, "guard"),
                ],
            },
            ticks=12,
        )
        self.assertEqual(
            [(r.verb, r.accepted, r.reason) for r in game.receipts(1)],
            [
                ("move", True, ""),
                ("build", True, ""),
                ("research", False, "unknown_or_outdated_tech"),
                ("idle", False, "conflict"),
                ("guard", False, "conflict"),
            ],
        )
        self.assertEqual(
            [(r.verb, r.accepted, r.reason) for r in game.receipts(3)],
            [
                ("build", True, ""),
                ("research", False, "unknown_or_outdated_tech"),
                ("move", True, ""),
            ],
        )

        # 4. Build dock on island 1 south shore and finish dock + both smiths.
        advance(
            {1: [Order(v1_workers[1].id, "build", point=(12.5, shore_y + 1.5), item="dock")], 3: []},
            ticks=84,
        )
        dock1 = _by_kind(game, 1, "dock")[0]
        smith1 = _by_kind(game, 1, "smith")[0]
        smith3 = _by_kind(game, 3, "smith")[0]
        self.assertTrue(dock1.finished and smith1.finished and smith3.finished)

        # 5. Train transport and embark two passengers (scout + villager).
        advance({1: [Order(dock1.id, "train", item="transport")], 3: []}, ticks=96)
        ship = _by_kind(game, 1, "transport")[0]
        advance(
            {
                1: [
                    Order(ship.id, "move", point=(15.5, shore_y + 0.5)),
                    Order(v1_scout.id, "move", point=(15.5, shore_y - 0.5)),
                    Order(v1_workers[1].id, "move", point=(14.5, shore_y - 0.5)),
                ],
                3: [],
            },
            ticks=16,
        )
        advance(
            {
                1: [
                    Order(v1_scout.id, "board", ship.id),
                    Order(v1_workers[1].id, "board", ship.id),
                ],
                3: [],
            },
            ticks=12,
        )
        ship = _by_kind(game, 1, "transport")[0]
        self.assertEqual(ship.capacity_used, 2)

        # 6. Start cross-sea voyage, incomplete production, research, and cargo gather,
        #    while verifying embarked-passenger order rejection ("unavailable").
        v1_food = next(r[0] for r in game.observe(1).resources if r[1] == "food" and r[4] == "land")
        v1_carrier = next(u for u in _by_kind(game, 1, "villager") if not u.inside)
        advance(
            {
                1: [
                    Order(ship.id, "move", point=(24.5, shore_y + 4.5)),
                    Order(v1_tc.id, "train", item="villager"),
                    Order(smith1.id, "research", item="fletching"),
                    Order(v1_carrier.id, "gather", v1_food),
                    Order(v1_scout.id, "move", point=(12.5, 12.5)),
                ],
                3: [
                    Order(v3_tc.id, "train", item="villager"),
                    Order(smith3.id, "research", item="forging"),
                ],
            },
            ticks=20,
        )
        self.assertEqual(game.receipts(1)[-1].reason, "unavailable")

        # Open-water unload is rejected and sanitized to "rejected", then sail toward island 2 shore.
        ship = _by_kind(game, 1, "transport")[0]
        advance(
            {
                1: [Order(ship.id, "unload", point=ship.pos)],
                3: [],
            },
            ticks=2,
        )
        self.assertEqual((game.receipts(1)[0].accepted, game.receipts(1)[0].reason), (False, "rejected"))

        # Confirm all mid-flight states are simultaneously live at the save point.
        obs1 = game.observe(1)
        obs3 = game.observe(3)
        ship = _by_kind(game, 1, "transport")[0]
        passengers = [u for u in obs1.own if u.inside == ship.id]
        carrying = [u for u in obs1.own if u.cargo > 0]
        self.assertEqual(len(passengers), 2)
        self.assertEqual(ship.capacity_used, 2)
        self.assertTrue(carrying)
        self.assertEqual(_by_kind(game, 1, "town_center")[0].queue, ("villager",))
        self.assertEqual(_by_kind(game, 1, "smith")[0].queue, ("fletching",))
        self.assertEqual(_by_kind(game, 3, "smith")[0].queue, ("forging",))

        with TemporaryDirectory() as tmp:
            mid_path = Path(tmp) / "islands_2v1_mid.json"
            mid_sig = game.save(mid_path)
            saved_bytes = game.dumps()
            saved_turn = game.turn.index
            saved_tick = game.tick

            loaded = Session.load(mid_path, expected=mid_sig)
            self.assertEqual(loaded.dumps(), saved_bytes)
            self.assertEqual(loaded.required, (1, 3))
            self.assertEqual(loaded.observe(1), obs1)
            self.assertEqual(loaded.observe(3), obs3)

            # 7. Divergent fork must not reverse-pollute the original session.
            branch = game.fork()
            b_ship = _by_kind(branch, 1, "transport")[0]
            b_sm1 = _by_kind(branch, 1, "smith")[0]
            b_sm3 = _by_kind(branch, 3, "smith")[0]
            branch.step(
                {
                    1: [Order(b_ship.id, "move", point=(10.5, shore_y + 2.5)), Order(b_sm1.id, "cancel")],
                    3: [Order(b_sm3.id, "cancel")],
                },
                ticks=20,
            )
            self.assertEqual(game.dumps(), saved_bytes)
            self.assertNotEqual(branch.checksum, game.checksum)
            self.assertEqual(_by_kind(branch, 1, "smith")[0].queue, ())
            self.assertLess(_by_kind(branch, 1, "transport")[0].pos[0], ship.pos[0])

            # 8. Continue both original and loaded sessions identically through voyage,
            #    production, cargo delivery, research completion, landing, and seat-3 handback.
            stock1_before = obs1.stock
            pop1_before = obs1.pop
            passenger_ids = {u.id for u in passengers}
            for s in (game, loaded):
                sh = _by_kind(s, 1, "transport")[0]
                s.step({1: [Order(sh.id, "move", point=(27.5, shore_y + 0.5))], 3: []}, ticks=84)
            for seat in game.seats:
                recorded[seat].append(game.frame(seat))

            for s in (game, loaded):
                sh = _by_kind(s, 1, "transport")[0]
                s.step({1: [Order(sh.id, "unload", point=(27.5, shore_y - 0.5))], 3: []}, ticks=8)
            for seat in game.seats:
                recorded[seat].append(game.frame(seat))
            self.assertEqual(
                [(r.verb, r.accepted, r.reason) for r in game.receipts(1)],
                [("unload", True, "")],
            )

            for s in (game, loaded):
                s.control(manual=[1])
                s.step({1: []}, ticks=6)
            for seat in game.seats:
                recorded[seat].append(game.frame(seat))

            # Verify completed in-flight transitions and exact original/loaded parity.
            final_obs1 = game.observe(1)
            final_obs3 = game.observe(3)
            self.assertIn("fletching", final_obs1.techs)
            self.assertIn("forging", final_obs3.techs)
            self.assertGreater(final_obs1.stock[0], stock1_before[0])
            self.assertGreater(final_obs1.pop, pop1_before)
            self.assertEqual(_by_kind(game, 1, "transport")[0].capacity_used, 0)
            self.assertEqual(sum(bool(u.inside) for u in final_obs1.own), 0)
            landed = [u for u in final_obs1.own if u.id in passenger_ids]
            self.assertEqual(len(landed), 2)
            self.assertTrue(all(u.pos[0] >= 25.0 for u in landed))
            post_save_events = [e for e in game.referee_events() if e["tick"] > saved_tick]
            self.assertTrue(
                any(e["event"] == "delivery" and (e["actor"] >> 32) == 1 for e in post_save_events)
            )
            self.assertEqual(game.dumps(), loaded.dumps())
            self.assertEqual(game.referee_report(), loaded.referee_report())
            self.assertEqual(game.referee_events(), loaded.referee_events())
            for seat in game.seats:
                self.assertEqual(game.frame(seat), loaded.frame(seat))

            # 9. Seat frame replay consistency and rewound divergence isolation.
            final_path = Path(tmp) / "islands_2v1_final.json"
            final_sig = game.save(final_path)
            self.assertEqual(Session.verify(final_path, expected=final_sig), game.turn)
            for seat in game.seats:
                self.assertEqual(
                    Session.replay(final_path, seat, expected=final_sig),
                    tuple(recorded[seat]),
                )

            rewound = Session.load(final_path, expected=final_sig, at=saved_turn)
            self.assertEqual(rewound.dumps(), saved_bytes)
            self.assertEqual(rewound.required, (1, 3))
            rewound.step(
                {1: [Order(_by_kind(rewound, 1, "smith")[0].id, "cancel")], 3: []},
                ticks=12,
            )
            self.assertNotIn("fletching", rewound.observe(1).techs)
            self.assertEqual(game.dumps(), final_path.read_bytes())

    def test_armies_2v1_custom_roster_takeover_elimination_required_replay_and_fork(self):
        """3-seat 2v1 custom-unit battle (sim.armies factory): mid-battle multi-seat
        takeover, mid-match elimination shrinking `required`, save/load parity through
        settlement, full seat frame replay including defeated seat, and pre-elimination rewind.
        """
        factories = {"armies": session_factory()}
        cfg = {
            "schema": "sim.armies.v1",
            "map": {"terrain": "open", "width": 44, "height": 26},
            "hz": 4,
            "interval": 1.0,
            "limit_s": 60,
            "victory": "last_standing",
            "seats": [
                {"id": 2, "team": 1, "tactic": "focus", "pos": [14.5, 13.0], "roster": "archer:2"},
                {"id": 5, "team": 1, "tactic": "charge", "pos": [10.5, 13.0], "roster": "knight:4"},
                {"id": 9, "team": 2, "tactic": "focus", "pos": [18.5, 13.0], "roster": "knight:3"},
            ],
        }
        game = Session.create("armies", cfg, seed=19, factories=factories)
        self.assertEqual(game.seats, (2, 5, 9))
        self.assertEqual(game.required, ())
        recorded = {s: [game.frame(s)] for s in game.seats}

        def advance(batch=None, *, ticks=None):
            step = game.step(batch, ticks=ticks)
            for s in game.seats:
                recorded[s].append(game.frame(s))
            return step

        # 1. Native opening turn, then take manual control of seat 2 (ally) and seat 9 (rival).
        advance()
        game.control(manual=[2, 9])
        self.assertEqual(game.required, (2, 9))

        obs2 = game.observe(2)
        obs9 = game.observe(9)
        s2_enemy = next(c.id for c in obs2.visible if c.owner == 9)
        s9_archer = next(c.id for c in obs9.visible if c.owner == 2)

        advance(
            {
                2: [
                    Order(obs2.own[0].id, "attack", s2_enemy),
                    Order(obs2.own[1].id, "idle"),
                    Order(obs2.own[1].id, "guard"),
                ],
                9: [Order(u.id, "attack", s9_archer) for u in obs9.own],
            }
        )
        self.assertEqual(
            [(r.verb, r.accepted, r.reason) for r in game.receipts(2)],
            [("attack", True, ""), ("idle", False, "conflict"), ("guard", False, "conflict")],
        )
        self.assertTrue(all(r.accepted for r in game.receipts(9)))

        pre_elim_turn = game.turn.index
        pre_elim_bytes = game.dumps()

        # 2. Fight until seat 2 is eliminated while seat 5 vs seat 9 continues.
        for _ in range(20):
            if 2 not in game.active:
                break
            batch = {k: [] for k in game.required}
            if 9 in batch:
                v9 = game.observe(9)
                archers = [c.id for c in v9.visible if c.owner == 2]
                if archers:
                    batch[9] = [Order(u.id, "attack", archers[0]) for u in v9.own]
            advance(batch)

        self.assertFalse(game.done)
        self.assertEqual(game.active, (5, 9))
        self.assertEqual(game.required, (9,))
        self.assertFalse(game.frame(2).active)

        # Passing a batch for the already-eliminated seat must fail without mutating state.
        ck_post_elim = game.checksum
        with self.assertRaises(ValueError):
            game.step({2: [], 9: []})
        self.assertEqual(game.checksum, ck_post_elim)

        with TemporaryDirectory() as tmp:
            mid_path = Path(tmp) / "armies_post_elim.json"
            mid_sig = game.save(mid_path)
            loaded = Session.load(mid_path, expected=mid_sig, factories=factories)
            self.assertEqual(loaded.active, (5, 9))
            self.assertEqual(loaded.required, (9,))
            self.assertEqual(loaded.dumps(), game.dumps())

            # Fork after elimination and diverge (retreat seat 9) without polluting original.
            fork_branch = game.fork()
            fork_branch.step(
                {9: [Order(u.id, "move", point=(42.5, 13.0)) for u in fork_branch.observe(9).own]}
            )
            self.assertEqual(game.dumps(), mid_path.read_bytes())
            self.assertNotEqual(fork_branch.checksum, game.checksum)

            # 3. Continue both original and loaded sessions identically to settlement.
            while not game.done:
                v9 = game.observe(9)
                self.assertEqual(v9, loaded.observe(9))
                enemies = [c.id for c in v9.visible if c.owner not in v9.allies]
                cmds = [Order(u.id, "attack", enemies[0]) for u in v9.own] if enemies else []
                advance({9: cmds})
                loaded.step({9: cmds})

            self.assertTrue(game.done)
            self.assertEqual(game.active, ())
            self.assertEqual(game.required, ())
            self.assertEqual(game.dumps(), loaded.dumps())
            self.assertEqual(game.referee_report(), loaded.referee_report())
            self.assertEqual(game.referee_events(), loaded.referee_events())

            # 4. Replay every seat (including eliminated seat 2) and test pre-elimination rewind.
            final_path = Path(tmp) / "armies_final.json"
            final_sig = game.save(final_path)
            for seat in game.seats:
                self.assertEqual(
                    Session.replay(final_path, seat, expected=final_sig, factories=factories),
                    tuple(recorded[seat]),
                )

            rewound = Session.load(final_path, expected=final_sig, at=pre_elim_turn, factories=factories)
            self.assertEqual(rewound.dumps(), pre_elim_bytes)
            self.assertEqual(rewound.active, (2, 5, 9))
            self.assertEqual(rewound.required, (2, 9))
            rewound.step(
                {
                    2: [Order(u.id, "move", point=(2.5, 13.0)) for u in rewound.observe(2).own],
                    9: [Order(u.id, "move", point=(42.5, 13.0)) for u in rewound.observe(9).own],
                }
            )
            self.assertIn(2, rewound.active)
            self.assertEqual(rewound.required, (2, 9))
            self.assertEqual(game.dumps(), final_path.read_bytes())

    def test_arena_custom_duel_multi_seat_takeover_save_load_replay_and_fork(self):
        """Built-in Session.arena custom-unit battle: dual-seat manual takeover,
        distinct per-seat rejections, save/load, non-polluting fork, handback to native
        tactics, completion clearing `required`, and seat frame replay parity.
        """
        cfg = Arena(Army("knight:3", "focus"), Army("pikeman:4", "charge"), distance=7, limit_s=40)
        game = Session.arena(cfg, seed=23)
        recorded = {s: [game.frame(s)] for s in game.seats}

        def advance(batch=None):
            step = game.step(batch)
            for s in game.seats:
                recorded[s].append(game.frame(s))
            return step

        advance()
        game.control(manual=[1, 2])
        self.assertEqual(game.required, (1, 2))

        o1, o2 = game.observe(1), game.observe(2)
        advance(
            {
                1: [
                    Order(o1.own[0].id, "attack", o1.visible[0].id),
                    Order(o1.own[1].id, "idle"),
                    Order(o1.own[1].id, "guard"),
                ],
                2: [
                    Order(o2.own[0].id, "attack", o2.visible[0].id),
                    Order(o2.own[1].id, "unload"),
                ],
            }
        )
        self.assertEqual(
            [(r.verb, r.accepted, r.reason) for r in game.receipts(1)],
            [("attack", True, ""), ("idle", False, "conflict"), ("guard", False, "conflict")],
        )
        self.assertEqual(
            [(r.verb, r.accepted, r.reason) for r in game.receipts(2)],
            [("attack", True, ""), ("unload", False, "not_a_carrier")],
        )

        with TemporaryDirectory() as tmp:
            mid_path = Path(tmp) / "arena_mid.json"
            mid_sig = game.save(mid_path)
            loaded = Session.load(mid_path, expected=mid_sig)
            self.assertEqual(loaded.dumps(), game.dumps())
            self.assertEqual(loaded.required, (1, 2))

            branch = game.fork()
            branch.step(
                {
                    1: [Order(u.id, "move", point=(2.5, 9.0)) for u in branch.observe(1).own],
                    2: [],
                }
            )
            self.assertEqual(game.dumps(), mid_path.read_bytes())
            self.assertNotEqual(branch.checksum, game.checksum)

            # Hand both seats back to built-in tactics and run to settlement.
            game.control()
            loaded.control()
            self.assertEqual(game.required, ())
            while not game.done:
                advance()
                loaded.step()

            self.assertTrue(game.done)
            self.assertEqual(game.active, ())
            self.assertEqual(game.required, ())
            self.assertEqual(game.dumps(), loaded.dumps())
            self.assertEqual(game.referee_report(), loaded.referee_report())
            self.assertEqual(game.referee_events(), loaded.referee_events())

            final_path = Path(tmp) / "arena_final.json"
            final_sig = game.save(final_path)
            for seat in game.seats:
                self.assertEqual(
                    Session.replay(final_path, seat, expected=final_sig),
                    tuple(recorded[seat]),
                )


if __name__ == "__main__":
    unittest.main()
