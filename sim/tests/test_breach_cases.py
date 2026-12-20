"""Offline command-verification fixtures for wall breaching and forward-TC fire."""
from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Order, Rules, scenario
from sim.economy import audit
from sim.session import Session

SIM_DIR = Path(__file__).resolve().parent.parent
WALL_JSON = SIM_DIR / "examples" / "breach_wall.json"
TC_JSON = SIM_DIR / "examples" / "breach_forward_tc.json"
STANDARD_RULES = SIM_DIR / "standard.json"


def _hold(session: Session) -> dict[int, list[Order]]:
    return {seat: [] for seat in session.required}


def _find_own(session: Session, seat: int, kind: str, *, pos=None):
    return [
        u for u in session.observe(seat).own
        if u.kind == kind and (pos is None or u.pos == pos)
    ]


class BreachScenarioFixtures(unittest.TestCase):
    def test_relative_launch_from_sim_dir_and_standard_rules(self):
        std = Rules.load(STANDARD_RULES)
        prev = Path.cwd()
        try:
            os.chdir(SIM_DIR)
            for rel in ("examples/breach_wall.json", "examples/breach_forward_tc.json"):
                for rules in (None, std):
                    game = Session.scenario(rel, rules=rules)
                    game.step(_hold(game), ticks=4)
                    audit(game._world)
        finally:
            os.chdir(prev)

        wall = Session.scenario(WALL_JSON)
        tc = Session.scenario(TC_JSON)
        self.assertEqual(wall.seats, (3, 8, 14))
        self.assertEqual(tc.seats, (5, 12))
        self.assertEqual(wall.observe(3).allies, (3, 8))
        self.assertEqual(wall.observe(14).allies, (14,))

    def test_wall_blocks_until_ram_breaches_and_recalculates_route(self):
        game = Session.scenario(WALL_JSON)
        raider = _find_own(game, 8, "knight")[0]
        wall_c = _find_own(game, 14, "wall", pos=(10.5, 4.5))[0]
        self.assertLess(raider.pos[0], 10.0)

        # Advance up to 35s (wall breaks at 35.25s): raider must stay strictly west of wall.
        for _ in range(7):
            game.step(_hold(game), ticks=20)
            self.assertTrue(_find_own(game, 14, "wall", pos=(10.5, 4.5)))
            self.assertLess(_find_own(game, 8, "knight")[0].pos[0], 10.0, "unit crossed intact wall")
        rev_before = game._world.routes[8].revision

        # Advance past breach (t=52s): wall falls, route layer updates, raider arrives east.
        game.step(_hold(game), ticks=68)
        self.assertGreater(game._world.routes[8].revision, rev_before)
        self.assertEqual(len(_find_own(game, 14, "wall")), 4)
        self.assertEqual(_find_own(game, 8, "knight")[0].pos, (16.5, 4.5))

        events = game.referee_events()
        blocked_ticks = [e["tick"] for e in events if e["event"] == "blocked" and e["actor"] == raider.id]
        death_ticks = [e["tick"] for e in events if e["event"] == "death" and e["actor"] == wall_c.id]
        start_ticks = [e["tick"] for e in events if e["event"] == "start" and e["actor"] == raider.id]
        arrive_ticks = [e["tick"] for e in events if e["event"] == "arrive" and e["actor"] == raider.id]
        self.assertTrue(blocked_ticks and death_ticks and start_ticks and arrive_ticks)
        self.assertLess(blocked_ticks[0], death_ticks[0])
        self.assertLess(death_ticks[0], start_ticks[0])
        self.assertLess(start_ticks[0], arrive_ticks[0])
        audit(game._world)

    def test_defender_repair_holds_or_delays_breach_and_spends_stone(self):
        base = Session.scenario(WALL_JSON)
        # Ram lands first hit on tick 1 so the center wall is damaged (900 -> 775).
        base.step(_hold(base), ticks=4)
        wall_c = _find_own(base, 14, "wall", pos=(10.5, 4.5))[0]
        masons = _find_own(base, 14, "villager")
        self.assertEqual(wall_c.hp, 775)
        self.assertEqual(base.observe(14).stock[3], 20)

        # 3 masons (25 HP/s) match 1 ram (125 dmg / 5s = 25 HP/s): wall holds past breach time.
        hold_wall = base.fork()
        hold_wall.step(
            {3: [], 8: [], 14: [Order(m.id, "repair", wall_c.id) for m in masons]},
            ticks=4,
        )
        self.assertTrue(all(r.accepted for r in hold_wall.receipts(14)))
        for _ in range(9):
            hold_wall.step(_hold(hold_wall), ticks=20)
            self.assertLess(_find_own(hold_wall, 8, "knight")[0].pos[0], 10.0)

        wall_after = _find_own(hold_wall, 14, "wall", pos=(10.5, 4.5))
        self.assertEqual(len(wall_after), 1)
        self.assertGreater(wall_after[0].hp, 0)
        self.assertLess(hold_wall.observe(14).stock[3], 20)
        audit(hold_wall._world)

        # 1 mason (12.5 HP/s) only slows the breach; wall breaks later and raider still crosses.
        slow_breach = base.fork()
        slow_breach.step(
            {3: [], 8: [], 14: [Order(masons[0].id, "repair", wall_c.id)]},
            ticks=4,
        )
        # At t=50s (past the 35.25s un-repaired breach), the wall is still standing.
        slow_breach.step(_hold(slow_breach), ticks=192)
        self.assertTrue(_find_own(slow_breach, 14, "wall", pos=(10.5, 4.5)))
        self.assertLess(_find_own(slow_breach, 8, "knight")[0].pos[0], 10.0)
        # By t=80s, 1 mason can no longer keep up: wall breaks and raider arrives east.
        slow_breach.step(_hold(slow_breach), ticks=120)
        self.assertFalse(_find_own(slow_breach, 14, "wall", pos=(10.5, 4.5)))
        self.assertLess(slow_breach.observe(14).stock[3], 20)
        self.assertEqual(_find_own(slow_breach, 8, "knight")[0].pos, (16.5, 4.5))
        audit(slow_breach._world)

    def test_rebuild_wall_reseals_gap_and_reblocks_raider(self):
        game = Session.scenario(WALL_JSON)
        raider = _find_own(game, 8, "knight")[0]
        # Keep raider idle on the west side while the ram clears the center wall.
        game.step({3: [], 8: [Order(raider.id, "idle")], 14: []}, ticks=148)
        self.assertFalse(_find_own(game, 14, "wall", pos=(10.5, 4.5)))

        # Defender spends 5 stone to place a new wall foundation in the gap, then raider moves.
        mason = _find_own(game, 14, "villager")[0]
        ram = _find_own(game, 3, "ram")[0]
        game.step(
            {
                3: [Order(ram.id, "idle")],
                8: [Order(raider.id, "move", point=(16.5, 4.5))],
                14: [Order(mason.id, "build", point=(10.5, 4.5), item="wall")],
            },
            ticks=40,
        )
        self.assertTrue(game.receipts(14)[0].accepted)
        self.assertEqual(game.observe(14).stock[3], 15)
        self.assertLess(_find_own(game, 8, "knight")[0].pos[0], 10.0)
        self.assertGreaterEqual(game.referee_report()["events"].get("blocked", 0), 1)
        audit(game._world)

    def test_forward_tc_builders_pulloff_cancel_and_garrison_fire(self):
        base = Session.scenario(TC_JSON)
        tc = _find_own(base, 5, "town_center")[0]
        vills = _find_own(base, 5, "villager")
        self.assertFalse(tc.finished)
        self.assertEqual(base.observe(5).stock, (0, 75, 0, 50))
        self.assertEqual(base.observe(5).limit, 5)

        # Branch A: pull builder off -> no visible construction work, stalls, cannot garrison.
        pulled = base.fork()
        pulled.step({5: [Order(vills[0].id, "idle")], 12: []}, ticks=4)
        self.assertEqual(pulled.observe(12).building_workers, ())
        pulled.step({5: [Order(vills[1].id, "board", tc.id)], 12: []}, ticks=40)
        self.assertFalse(pulled.receipts(5)[0].accepted)
        self.assertEqual(pulled.receipts(5)[0].reason, "cannot_board")
        tc_pulled = _find_own(pulled, 5, "town_center")[0]
        self.assertFalse(tc_pulled.finished)
        self.assertEqual(tc_pulled.hp, 1)
        self.assertEqual(pulled.observe(5).limit, 5)

        # Sub-branch A1: enemy destroys abandoned 1-HP foundation -> resources lost.
        razed = pulled.fork()
        tc_handle = next(c.id for c in razed.observe(12).visible if c.kind == "town_center")
        militia_12 = _find_own(razed, 12, "militia")
        razed.step(
            {5: [], 12: [Order(m.id, "attack", tc_handle) for m in militia_12]},
            ticks=40,
        )
        self.assertFalse(_find_own(razed, 5, "town_center"))
        self.assertEqual(razed.observe(5).stock, (0, 75, 0, 50))
        self.assertEqual(razed.referee_report()["players"]["5"]["lost"].get("town_center"), 1)
        audit(razed._world)

        # Sub-branch A2: cancel_build on intact foundation refunds paid wood and stone.
        cancelled = pulled.fork()
        cancelled.step({5: [Order(tc.id, "cancel_build")], 12: []}, ticks=4)
        self.assertTrue(cancelled.receipts(5)[0].accepted)
        self.assertFalse(_find_own(cancelled, 5, "town_center"))
        self.assertEqual(cancelled.observe(5).stock, (0, 350, 0, 150))
        audit(cancelled._world)

        # Branch B: 1 builder vs 4 builders over the same 80s window.
        one_builder = base.fork()
        one_builder.step({5: [], 12: []}, ticks=4)
        self.assertEqual(len(one_builder.observe(12).building_workers), 1)
        one_builder.step({5: [], 12: []}, ticks=316)
        tc_one = _find_own(one_builder, 5, "town_center")[0]
        self.assertFalse(tc_one.finished)
        self.assertLess(tc_one.hp, 2400)
        self.assertEqual(one_builder.observe(5).limit, 5)

        four_builders = base.fork()
        four_builders.step(
            {5: [Order(v.id, "finish", tc.id) for v in vills[1:]], 12: []},
            ticks=4,
        )
        self.assertEqual(len(four_builders.observe(12).building_workers), 4)
        four_builders.step({5: [], 12: []}, ticks=316)
        tc_done = _find_own(four_builders, 5, "town_center")[0]
        self.assertTrue(tc_done.finished)
        self.assertEqual(tc_done.hp, 2400.0)
        self.assertEqual(four_builders.observe(5).limit, 10)
        audit(four_builders._world)

        # Branch C: finished TC without garrison vs 1 garrisoned vs 4 garrisoned (+16s).
        ungarrisoned = four_builders.fork()
        ungarrisoned.step({5: [], 12: []}, ticks=64)
        self.assertEqual(ungarrisoned.referee_report()["events"].get("fire", 0), 0)
        self.assertEqual([u.hp for u in _find_own(ungarrisoned, 12, "militia")], [40, 40])

        crew_one = four_builders.fork()
        crew_one.step({5: [Order(vills[0].id, "board", tc_done.id)], 12: []}, ticks=64)
        self.assertEqual(_find_own(crew_one, 5, "town_center")[0].capacity_used, 1)
        self.assertGreater(crew_one.referee_report()["events"].get("fire", 0), 0)
        hp_one = sorted(u.hp for u in _find_own(crew_one, 12, "militia"))
        self.assertEqual(hp_one, [8, 40])

        crew_four = four_builders.fork()
        crew_four.step({5: [Order(v.id, "board", tc_done.id) for v in vills], 12: []}, ticks=64)
        self.assertEqual(_find_own(crew_four, 5, "town_center")[0].capacity_used, 4)
        fire_events = [e for e in crew_four.referee_events() if e["event"] == "fire"]
        self.assertTrue(fire_events and all(e["shots"] == 3 for e in fire_events))
        self.assertEqual(_find_own(crew_four, 12, "militia"), [])
        self.assertEqual(crew_four.referee_report()["players"]["12"]["lost"].get("militia"), 2)

        # Unloading clears garrison and stops further TC fire.
        crew_four.step({5: [Order(tc_done.id, "unload")], 12: []}, ticks=4)
        self.assertEqual(_find_own(crew_four, 5, "town_center")[0].capacity_used, 0)
        audit(crew_four._world)

    def test_takeover_rollback_save_load_parity_and_economy_audit(self):
        game = Session.scenario(WALL_JSON)
        # Step 1s with all manual seats, then take over only seat 14 while 3 & 8 hold orders.
        game.step(_hold(game), ticks=4)
        game.control(manual=[14])
        wall_c = _find_own(game, 14, "wall", pos=(10.5, 4.5))[0]
        masons = _find_own(game, 14, "villager")
        game.step({14: [Order(m.id, "repair", wall_c.id) for m in masons]}, ticks=40)
        game.step({14: []}, ticks=140)
        self.assertEqual(len(_find_own(game, 14, "wall", pos=(10.5, 4.5))), 1)
        self.assertLess(_find_own(game, 8, "knight")[0].pos[0], 10.0)

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "wall_session.json"
            digest = game.save(path)
            self.assertEqual(Session.verify(path, expected=digest), game.turn)

            restored = Session.load(path, expected=digest)
            self.assertEqual(restored.checksum, game.checksum)
            self.assertEqual(restored.dumps(), game.dumps())
            self.assertEqual(restored.frame(14), game.frame(14))
            self.assertEqual(restored.referee_events(), game.referee_events())

            frames = Session.replay(path, 14, expected=digest)
            self.assertEqual(frames[-1], game.frame(14))

            # Roll back to turn 1 (before repair), switch order to hold idle -> wall breaks.
            rolled = Session.load(path, expected=digest, at=1)
            self.assertEqual(rolled.turn.index, 1)
            self.assertEqual(rolled.manual, (14,))
            rolled.step({14: []}, ticks=180)
            self.assertFalse(_find_own(rolled, 14, "wall", pos=(10.5, 4.5)))
            self.assertEqual(_find_own(rolled, 8, "knight")[0].pos, (16.5, 4.5))
            self.assertEqual(rolled.observe(14).stock[3], 20)
            self.assertNotEqual(rolled.checksum, game.checksum)
            audit(rolled._world)

            # Original file and loaded state are unaffected by the rolled-back branch.
            self.assertEqual(Session.load(path, expected=digest).checksum, game.checksum)

        # Direct scenario.reset + economy.audit check on both JSON fixtures.
        for path in (WALL_JSON, TC_JSON):
            world = scenario.reset(path)
            world.advance(until=10)
            audit(world)


if __name__ == "__main__":
    unittest.main()
