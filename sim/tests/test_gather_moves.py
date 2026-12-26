"""Zero-progress direct worker moves yield to positive gatherer shares; real tasks stay intact.

Every script here is a short public stand-in on public reference rules. Nothing in this file is
evidence about a third-party AI or about Build 188329.
"""
from __future__ import annotations

from copy import deepcopy
import json
from math import dist, floor
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World, wildlife
from sim.accounting import summarize
from sim.economy import audit
from sim.match import Match, openings, setup
from sim.native import unified
from sim.per import Seat, host_snapshot
from sim.per.host_catalog import Catalog
from sim.per.host_controller import HostController, SHARES
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.host_probe import probe
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.session import ReplayError, codec, graph
from sim.tests.test_gather_access import LIBRARY, legacy, mirrored
from sim.tests.test_host_vm import script

RULES = Rules.load()
STD_RULES = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")


def _arrival_book(base=None, **arrival):
    book = deepcopy(openings() if base is None else base)
    book.setdefault("systems", {})["arrival"] = arrival or {"crowding_radii": 3, "building_edge": True}
    return book


def _crowded_scene(seat, text, *, book=None, auto_gather=True, allow_approximate=True,
                   crew=None, nodes=None, width=48, height=30, rules=RULES):
    """4 villagers clustered within <= 0.75 tiles of a shared point, with visible gatherable sites."""
    book = _arrival_book() if book is None else deepcopy(book)
    facing = 1 if seat == 1 else -1
    at = (lambda x, y: (x, y)) if seat == 1 else (lambda x, y: (width - x, y))
    foe = 3 - seat
    grid = Grid.plain(width, height)
    systems = book.get("systems")
    w = World(grid, [Slot(1, stock=(200, 200, 100, 150), facing=1),
                     Slot(2, stock=(200, 200, 100, 150), facing=-1)],
              rules=rules, hz=2, trace=True, limit_s=600, systems=systems)
    home = at(10, 15)
    w.spawn(seat, "town_center", home)
    w.spawn(foe, "town_center", at(width - 6, height - 6))
    # Anchor point at (14.5, 13.5) in seat-1 frame; peers stand at 0.0, 0.45, 0.55, 0.70 tiles away.
    anchor = at(14.5, 13.5)
    positions = crew or [(14.5, 13.5), (14.95, 13.5), (14.5, 14.05), (13.8, 13.5)]
    workers = [w.spawn(seat, "villager", at(*p)) for p in positions]
    sites = nodes if nodes is not None else {
        "food": ("food", (12.5, 16.5), 400),
        "wood": ("wood", (16.5, 16.5), 400),
    }
    node_ids = {}
    for k, spec in sites.items():
        if len(spec) == 4:
            kind, p, amt, blocks = spec
            node_ids[k] = w.resource(kind, at(*p), amt, blocks=blocks)
        else:
            kind, p, amt = spec
            node_ids[k] = w.resource(kind, at(*p), amt)
    ai = HostController(
        script(text),
        Seat(seat, grid.rows, {seat: home, foe: at(width - 6, height - 6)}, facing=facing),
        rules=rules, book=book, auto_gather=auto_gather, allow_approximate=allow_approximate,
    )
    return w, ai, workers, node_ids, anchor, at


def _run_controller(w, ai, seat, seconds, *, every=2):
    accepted, rejected = [], []
    scans = 0
    for _ in range(seconds * w.hz):
        if w.tick % every == 0:
            view = w.observe(seat)
            orders = tuple(ai(view))
            scans += 1
            rows = w.issue({seat: orders})
            ai.acknowledge(view.tick, rows)
            for order, (_, _, reason) in zip(orders, rows, strict=True):
                label = ("helper/" if order.actor in ai.assisted else "") + order.verb
                (rejected if reason else accepted).append((w.tick, order.actor, label, reason))
        w.step()
    audit(w)
    return scans, accepted, rejected


def _point_goals(pt, *, gx=50):
    """PER statements storing precise hundredths (sn-target-point-adjustment 6) of ``pt``."""
    return (f"(set-strategic-number 292 6) "
            f"(set-goal {gx} {round(pt[0] * 100)}) (set-goal {gx + 1} {round(pt[1] * 100)})")


def _idle_move_script(pt, *, shares=(60, 40, 0, 0), filter_idle=True):
    food, wood, gold, stone = shares
    filt = "(up-filter-include -1 -1 -1 -1) (up-remove-objects search-local object-data-action != -1)" if filter_idle else ""
    return f"""
    (defrule (true) =>
      (set-strategic-number sn-food-gatherer-percentage {food})
      (set-strategic-number sn-wood-gatherer-percentage {wood})
      (set-strategic-number sn-gold-gatherer-percentage {gold})
      (set-strategic-number sn-stone-gatherer-percentage {stone})
      {_point_goals(pt)}
      (disable-self))
    (defrule (true) =>
      (up-full-reset-search)
      (up-find-local c: villager c: 10)
      {filt}
      (up-target-point 50 action-move -1 -1))
    """


class BlockedWorkerMoveTests(unittest.TestCase):
    """An accepted direct move into our own solid footprint can remain live forever."""

    def scene(self, seat, *, shares=(0, 100, 0, 0), book=None, **kwargs):
        point = (10.5 if seat == 1 else 37.5, 15.5)
        w, ai, workers, _, _, _ = _crowded_scene(
            seat, _idle_move_script(point, shares=shares), crew=[(14.5, 13.5)],
            book=openings() if book is None else book, **kwargs)
        uid = workers[0]
        _, batch, rows = _scan_once(w, ai, seat)
        self.assertEqual(batch, (Order(uid, "move", point=point),))
        self.assertFalse(rows[0][2])
        w.step()
        w.step()
        self.assertGreater(w.units[uid].blocked, 0)
        return w, ai, uid

    @mirrored
    def test_owned_blocked_order_yields_to_positive_shares_and_delivers(self, seat):
        for mode in (True, SHARES):
            with self.subTest(mode=mode):
                w, ai, uid = self.scene(seat, auto_gather=mode)
                _, accepted, _ = _run_controller(w, ai, seat, 90)
                self.assertIn((2, uid, "helper/gather", ""), accepted)
                self.assertIn("labor:own-building-blocked-move", ai.state.approximations)
                self.assertGreater(w.players[seat].totals.get("delivered", (0,) * 4)[1], 0)

    @mirrored
    def test_loaded_worker_must_deliver_before_reassignment(self, seat):
        point = (10.5 if seat == 1 else 37.5, 15.5)
        w, ai, workers, nodes, _, _ = _crowded_scene(
            seat, _idle_move_script(point, shares=(100, 0, 0, 0)), crew=[(14.5, 13.5)],
            book=openings())
        uid = workers[0]
        u = w.units[uid]
        wood = w.resource_handle(seat, nodes["wood"])
        self.assertFalse(w.issue({seat: (Order(uid, "gather", wood),)})[0][2])
        for _ in range(80):
            w.step()
            if u.cargo:
                break
        load = u.cargo
        self.assertGreater(load, 0)
        self.assertFalse(w.issue({seat: (Order(uid, "idle"),)})[0][2])
        w.step()
        self.assertEqual(_scan_once(w, ai, seat)[1], (Order(uid, "move", point=point),))
        w.step()
        self.assertGreater(u.blocked, 0)
        self.assertEqual(_scan_once(w, ai, seat)[1], (Order(uid, "drop"),))
        before = w.players[seat].stock[1]
        for _ in range(80):
            w.step()
            if not u.cargo:
                break
        self.assertEqual(u.cargo, 0)
        self.assertEqual(w.players[seat].stock[1], before + load)
        audit(w)


    @mirrored
    def test_manual_reissue_of_same_point_preserves_external_ownership(self, seat):
        w, ai, uid = self.scene(seat)
        current = w.units[uid].order
        self.assertFalse(w.issue({seat: (current,)})[0][2])
        w.step()
        self.assertEqual(_scan_once(w, ai, seat)[1], ())
        self.assertEqual(w.units[uid].order, current)
        self.assertNotIn(uid, ai.assisted)

    @mirrored
    def test_no_takeover_without_site_consent_or_ownership_tracking(self, seat):
        for options in (dict(nodes={}), dict(auto_gather=False), dict(shares=(0, 0, 0, 0)),
                        dict(allow_approximate=False), dict(book=legacy())):
            with self.subTest(options=tuple(options)):
                w, ai, uid = self.scene(seat, **options)
                self.assertEqual(_scan_once(w, ai, seat)[1], ())
                self.assertEqual(w.units[uid].order.verb, "move")
                self.assertNotIn("labor:own-building-blocked-move", ai.state.approximations)

    @mirrored
    def test_recheck_footprint_before_reassigning(self, seat):
        for replace in (False, True):
            with self.subTest(foreign_replacement=replace):
                w, ai, uid = self.scene(seat)
                home = next(u for u in w.units.values() if u.owner == seat and u.kind == "town_center")
                # Keep a drop-off available even after the target is gone.
                w.spawn(seat, "town_center", (6 if seat == 1 else 42, 23))
                w.kill(home, 0)
                if replace:
                    w.spawn(3 - seat, "town_center", home.pos)
                self.assertEqual(_scan_once(w, ai, seat)[1], ())
                self.assertEqual(w.units[uid].order.verb, "move")
                self.assertNotIn(uid, ai.assisted)
                if not replace:
                    pos = w.units[uid].pos
                    w.step()
                    self.assertNotEqual(w.units[uid].pos, pos)



class NearMoveRepairTests(unittest.TestCase):
    """Repeated zero-progress near-point moves must not starve positive gatherer shares."""

    @mirrored
    def test_crowded_near_moves_yield_to_gather_in_true_and_shares_modes(self, seat):
        for mode in (True, SHARES):
            for book_kind, base in (("new", None), ("legacy", legacy())):
                with self.subTest(mode=mode, book=book_kind):
                    book = _arrival_book(base)
                    anchor = (14.5, 13.5) if seat == 1 else (48 - 14.5, 13.5)
                    w, ai, workers, _, _, _ = _crowded_scene(
                        seat, _idle_move_script(anchor), book=book, auto_gather=mode, allow_approximate=True)
                    start_pos = {u: w.units[u].pos for u in workers}
                    self.assertTrue(all(dist(p, anchor) <= 0.75 for p in start_pos.values()))
                    scans, accepted, rejected = _run_controller(w, ai, seat, 45)
                    self.assertEqual(scans, 45)
                    self.assertFalse(rejected)
                    helper_gathers = [row for row in accepted if row[2] == "helper/gather"]
                    self.assertGreaterEqual(len(helper_gathers), 4)
                    # Every worker actually moved away from the stalled cluster, gathered and delivered.
                    self.assertTrue(all(dist(w.units[u].pos, start_pos[u]) > 0.5 for u in workers))
                    totals = w.players[seat].totals
                    self.assertGreater(sum(totals.get("collected", (0,) * 4)), 0)
                    self.assertGreater(sum(totals.get("delivered", (0,) * 4)), 0)
                    if mode == SHARES:
                        self.assertIn("labor:gatherer-shares", ai.state.approximations)
                    else:
                        self.assertNotIn("labor:gatherer-shares", ai.state.approximations)

    @mirrored
    def test_auto_gather_false_and_zero_shares_and_strict_boundaries_preserved(self, seat):
        anchor = (14.5, 13.5) if seat == 1 else (48 - 14.5, 13.5)
        # auto_gather=False: direct moves remain untouched, zero gathering.
        w, ai, workers, _, _, _ = _crowded_scene(
            seat, _idle_move_script(anchor), auto_gather=False, allow_approximate=True)
        start_pos = {u: w.units[u].pos for u in workers}
        _, accepted, _ = _run_controller(w, ai, seat, 15)
        self.assertTrue(any(row[2] == "move" for row in accepted))
        self.assertFalse(any(row[2] == "helper/gather" for row in accepted))
        self.assertEqual({u: w.units[u].pos for u in workers}, start_pos)
        self.assertEqual(sum(w.players[seat].totals.get("delivered", (0,) * 4)), 0)

        # auto_gather="shares" with zero shares: never allocates gatherers.
        w0, ai0, workers0, _, _, _ = _crowded_scene(
            seat, _idle_move_script(anchor, shares=(0, 0, 0, 0)), auto_gather=SHARES, allow_approximate=True)
        _, accepted0, _ = _run_controller(w0, ai0, seat, 10)
        self.assertFalse(any(row[2] == "helper/gather" for row in accepted0))
        self.assertEqual(sum(w0.players[seat].totals.get("delivered", (0,) * 4)), 0)

        # auto_gather="shares" in strict mode: still raises named approximation labor:gatherer-shares.
        ws, ais, _, _, _, _ = _crowded_scene(
            seat, _idle_move_script(anchor), auto_gather=SHARES, allow_approximate=False)
        with self.assertRaisesRegex(ScriptError, "labor:gatherer-shares"):
            ais(ws.observe(seat))

    @mirrored
    def test_building_edge_zero_progress_move_beyond_075_tiles_is_handled_without_distance_hack(self, seat):
        """A move to own TC center is > 2 tiles away, yet building_edge completes it in 0 displacement."""
        home = (10, 15) if seat == 1 else (48 - 10, 15)
        # Villager stands directly on the TC perimeter (distance 2.55 to TC center (10, 15)).
        crew = [(12.5, 15.5)]
        w, ai, workers, _, _, _ = _crowded_scene(
            seat, _idle_move_script(home), crew=crew, auto_gather=SHARES, allow_approximate=True)
        self.assertGreater(dist(w.units[workers[0]].pos, home), 2.0)
        _, accepted, _ = _run_controller(w, ai, seat, 40)
        # Scan 0 tries the move once and proves zero displacement; Scan 1 releases to helper/gather.
        self.assertTrue(any(row[2] == "move" for row in accepted))
        self.assertTrue(any(row[2] == "helper/gather" for row in accepted))
        self.assertGreater(sum(w.players[seat].totals.get("delivered", (0,) * 4)), 0)

    @mirrored
    def test_shifting_crowded_near_points_still_yield_after_first_empirical_proof(self, seat):
        """Even if the script slightly shifts the crowded destination each scan, it still yields."""
        p1 = (14.5, 13.5) if seat == 1 else (48 - 14.5, 13.5)
        p2 = (14.55, 13.55) if seat == 1 else (48 - 14.55, 13.55)
        text = f"""
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 60)
          (set-strategic-number sn-wood-gatherer-percentage 40)
          (set-goal 1 0)
          (disable-self))
        (defrule (goal 1 0) =>
          {_point_goals(p1, gx=50)}
          (set-goal 1 1)
          (up-full-reset-search) (up-find-local c: villager c: 10)
          (up-remove-objects search-local object-data-action != -1)
          (up-target-point 50 action-move -1 -1))
        (defrule (goal 1 1) =>
          {_point_goals(p2, gx=50)}
          (set-goal 1 0)
          (up-full-reset-search) (up-find-local c: villager c: 10)
          (up-remove-objects search-local object-data-action != -1)
          (up-target-point 50 action-move -1 -1))
        """
        w, ai, workers, _, _, _ = _crowded_scene(seat, text, auto_gather=True)
        _, accepted, _ = _run_controller(w, ai, seat, 45)
        self.assertGreaterEqual(sum(row[2] == "helper/gather" for row in accepted), 4)
        self.assertGreater(sum(w.players[seat].totals.get("delivered", (0,) * 4)), 0)

    @mirrored
    def test_adjacent_helper_gatherer_not_cancelled_by_repeated_exact_noop_move(self, seat):
        """A helper gatherer targeted with exact move(u.pos) keeps chopping and delivers without ping-pong."""
        # up-target-objects with action-move targeting itself produces Order(u, "move", point=u.pos)
        # (exact float position, 0 displacement) on every scan even while chopping or carrying to TC.
        text = """
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 100)
          (up-full-reset-search)
          (up-find-local c: villager c: 1)
          (up-set-target-object search-local c: 0)
          (up-get-object-data 0 60)
          (up-add-object-by-id search-remote g: 60)
          (up-target-objects 0 action-move -1 -1))
        """
        w, ai, workers, _, _, _ = _crowded_scene(
            seat, text, crew=[(14.5, 13.5)],
            nodes={"food": ("food", (14.5, 14.3), 400)}, auto_gather=SHARES)
        _, accepted, _ = _run_controller(w, ai, seat, 45)
        self.assertFalse(any(row[2] == "move" for row in accepted))
        self.assertGreater(sum(w.players[seat].totals.get("delivered", (0,) * 4)), 0)

    def test_no_site_restores_original_script_move_instead_of_dropping_it(self):
        """When helper has no site to assign, the script's move order is preserved."""
        anchor = (14.5, 13.5)
        w, ai, workers, _, _, _ = _crowded_scene(
            1, _idle_move_script(anchor), crew=[(14.5, 13.5)], nodes={}, auto_gather=True)
        orders = tuple(ai(w.observe(1)))
        self.assertEqual(orders, (Order(workers[0], "move", point=anchor),))
        self.assertFalse(ai.assisted)

    def test_fork_and_snapshot_preserve_move_proof_state(self):
        anchor = (14.5, 13.5)
        w, ai, workers, _, _, _ = _crowded_scene(1, _idle_move_script(anchor), auto_gather=SHARES)
        # Step through Scan 0 (proving zero displacement) so move_watch is populated before fork/snapshot.
        view = w.observe(1)
        batch = tuple(ai(view))
        ai.acknowledge(view.tick, w.issue({1: batch}))
        w.step()
        w.step()
        options = dict(classes=host_snapshot.CLASSES, derived=host_snapshot.DERIVED,
                       inputs={"world": w.rules, **host_snapshot.named_inputs(1, ai)})
        table = json.loads(codec.encode(graph.dump([w, ai], **options)))
        fork_w, fork_ai = deepcopy((w, ai))
        saved_w, saved_ai = graph.load(table, **options)
        results = []
        for cw, cai in ((w, ai), (fork_w, fork_ai), (saved_w, saved_ai)):
            _run_controller(cw, cai, 1, 35)
            results.append((cw.checksum(), cw.events, cw.players[1].totals))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])
        self.assertGreater(sum(results[0][2].get("delivered", (0,) * 4)), 0)


class CounterexampleTests(unittest.TestCase):
    """Real moves, short uncrowded moves, builds, retreats, scouts, gathers, and external orders stay intact."""

    @mirrored
    def test_genuine_long_and_short_uncrowded_moves_execute_fully(self, seat):
        """Even a 0.5-tile move on open ground MUST execute when it actually moves the worker."""
        far = (22.5, 13.5) if seat == 1 else (48 - 22.5, 13.5)
        short = (15.0, 18.5) if seat == 1 else (48 - 15.0, 18.5)
        # Worker 0 at (14.5, 13.5) moves 8 tiles to far; worker 1 at (14.5, 18.5) moves 0.5 tiles to short.
        text = f"""
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 60)
          (set-strategic-number sn-wood-gatherer-percentage 40)
          {_point_goals(far, gx=50)}
          {_point_goals(short, gx=52)}
          (up-full-reset-search)
          (up-find-local c: villager c: 2)
          (up-set-target-object search-local c: 0)
          (up-get-object-data 0 60)
          (up-set-target-object search-local c: 1)
          (up-get-object-data 0 61)
          (up-full-reset-search) (up-add-object-by-id search-local g: 60)
          (up-target-point 50 action-move -1 -1)
          (up-full-reset-search) (up-add-object-by-id search-local g: 61)
          (up-target-point 52 action-move -1 -1)
          (disable-self))
        """
        for mode in (True, SHARES):
            with self.subTest(mode=mode):
                w, ai, workers, _, _, _ = _crowded_scene(
                    seat, text, crew=[(14.5, 13.5), (14.5, 18.5)], auto_gather=mode)
                # After 1s (2 ticks), short worker (speed 0.8 -> 0.4/tick) has actually moved to short!
                # Far worker is still actively walking toward far!
                _run_controller(w, ai, seat, 2)
                self.assertEqual(w.units[workers[0]].order.verb, "move")
                self.assertGreater(dist(w.units[workers[0]].pos, (14.5, 13.5) if seat == 1 else (33.5, 13.5)), 1.0)
                self.assertLess(dist(w.units[workers[1]].pos, short), 1e-6)
                # Let far worker finish walking all 8 tiles (8 / 0.8 = 10s).
                _run_controller(w, ai, seat, 12)
                self.assertLess(dist(w.units[workers[0]].pos, far), 3.0)

    @mirrored
    def test_construction_and_distant_approach_and_assign_builders_are_never_hijacked(self, seat):
        site_x = 24 if seat == 1 else 48 - 24
        text = f"""
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 60)
          (set-strategic-number sn-wood-gatherer-percentage 40)
          (up-assign-builders c: house c: 2)
          (set-goal 50 {site_x}) (set-goal 51 15)
          (up-build-line 50 50 c: house)
          (disable-self))
        """
        w, ai, workers, _, _, _ = _crowded_scene(
            seat, text, crew=[(14.5, 13.5), (14.5, 14.5), (14.5, 15.5)],
            auto_gather=SHARES, allow_approximate=True)
        _run_controller(w, ai, seat, 45)
        self.assertGreaterEqual(w.constructed[seat, "house"], 1)
        self.assertGreater(sum(w.players[seat].totals.get("delivered", (0,) * 4)), 0)

    @mirrored
    def test_retreat_and_direct_retreat_move_are_preserved(self, seat):
        # 1) Explicit up-retreat-to on a far villager moves it home instead of gathering.
        text_retreat = """
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 100)
          (up-retreat-to town-center c: villager)
          (disable-self))
        """
        w, ai, workers, _, _, at = _crowded_scene(
            seat, text_retreat, crew=[(24.5, 15.5)],
            nodes={"food": ("food", (25.5, 15.5), 400)}, auto_gather=SHARES, allow_approximate=True)
        _run_controller(w, ai, seat, 12)
        self.assertLess(dist(w.units[workers[0]].pos, at(10, 15)), 8.0)

        # 2) Direct up-target-point retreat move pulls a helper gatherer away to the safe point (12.2 tiles -> ~16s).
        safe = at(10.5, 22.5)
        text_direct = f"""
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 100)
          {_point_goals(safe, gx=50)}
          (disable-self))
        (defrule (game-time >= 4) =>
          (up-full-reset-search) (up-find-local c: villager c: 1)
          (up-target-point 50 action-move -1 -1)
          (disable-self))
        """
        w2, ai2, workers2, _, _, _ = _crowded_scene(
            seat, text_direct, crew=[(20.5, 15.5)],
            nodes={"food": ("food", (21.0, 15.5), 400)}, auto_gather=SHARES, allow_approximate=True)
        _run_controller(w2, ai2, seat, 3)
        self.assertEqual(w2.units[workers2[0]].order.verb, "gather")
        _run_controller(w2, ai2, seat, 16)
        self.assertLess(dist(w2.units[workers2[0]].pos, safe), 1.0)

    @mirrored
    def test_scout_and_explicit_gather_are_preserved(self, seat):
        text = """
        (defrule (true) =>
          (set-strategic-number sn-wood-gatherer-percentage 100)
          (up-send-scout group-type-land-explore scout-center)
          (up-full-reset-search)
          (up-find-local c: villager c: 1)
          (up-filter-status c: status-resource c: list-active)
          (up-find-resource c: food c: 1)
          (up-target-objects 0 action-default -1 -1)
          (disable-self))
        """
        w, ai, workers, node_ids, _, at = _crowded_scene(
            seat, text, crew=[(14.5, 13.5), (14.5, 15.5)], auto_gather=SHARES, allow_approximate=True)
        scout = w.spawn(seat, "scout", at(12.5, 12.5))
        scout_start = w.units[scout].pos
        _run_controller(w, ai, seat, 15)
        # Scout explored, villager 0 stayed on explicit food despite 100% wood shares, villager 1 took wood.
        self.assertGreater(dist(w.units[scout].pos, scout_start), 4.0)
        self.assertEqual((w.units[workers[0]].order.verb, w.units[workers[0]].order.target),
                         ("gather", node_ids["food"]))
        self.assertEqual((w.units[workers[1]].order.verb, w.units[workers[1]].order.target),
                         ("gather", node_ids["wood"]))

    @mirrored
    def test_rejected_or_externally_cancelled_move_never_creates_false_proof(self, seat):
        anchor = (14.5, 13.5) if seat == 1 else (48 - 14.5, 13.5)
        far = (22.5, 13.5) if seat == 1 else (48 - 22.5, 13.5)

        # Case 1: Script's crowded move gets "conflict", external caller executes the move instead.
        w, ai, workers, _, _, _ = _crowded_scene(
            seat, _idle_move_script(anchor), crew=[(14.5, 13.5), (14.95, 13.5)], auto_gather=SHARES)
        v1 = workers[1]
        view0 = w.observe(seat)
        batch0 = tuple(ai(view0))
        self.assertIn(Order(v1, "move", point=anchor), batch0)
        # Conflict v1's move in World.issue, then issue the same move externally.
        rows = w.issue({seat: (*batch0, Order(v1, "move", point=anchor))})
        ai.acknowledge(view0.tick, rows[:len(batch0)])
        self.assertEqual(w.issue({seat: (Order(v1, "move", point=anchor),)})[0][2], "")
        w.step()
        w.step()
        # Scan 1 must NOT treat the rejected script move as proven stalled.
        batch1 = tuple(ai(w.observe(seat)))
        self.assertNotIn("stalled_moves", ai.state.memory)
        self.assertIn(Order(v1, "move", point=anchor), batch1)

        # Case 2: Script's REAL move to far is accepted, then external caller cancels it with idle!
        w2, ai2, workers2, _, _, _ = _crowded_scene(
            seat, _idle_move_script(far), crew=[(14.5, 13.5)], auto_gather=SHARES)
        v0 = workers2[0]
        view0 = w2.observe(seat)
        batch0 = tuple(ai2(view0))
        self.assertEqual(batch0, (Order(v0, "move", point=far),))
        ai2.acknowledge(view0.tick, w2.issue({seat: batch0}))
        # External caller immediately stops v0 before any step -> 0 displacement and idle!
        self.assertEqual(w2.issue({seat: (Order(v0, "idle"),)})[0][2], "")
        w2.step()
        w2.step()
        # Because view.commands serial advanced past the script's move serial, far is NOT falsely stalled!
        batch1 = tuple(ai2(w2.observe(seat)))
        self.assertNotIn("stalled_moves", ai2.state.memory)
        self.assertEqual(batch1, (Order(v0, "move", point=far),))


def _scan_once(w, ai, seat):
    """Run one scan and acknowledge its exact World.issue receipts."""
    view = w.observe(seat)
    batch = tuple(ai(view))
    rows = w.issue({seat: batch})
    ai.acknowledge(view.tick, rows)
    return view, batch, rows


def _p2_peer_branch_play(seat, *, mode=SHARES, base=None, clear_peer=True, snapshot=False):
    """Public P2 reproducer: worker stalls while peer occupies anchor, then peer leaves or stays."""
    book = _arrival_book(base)
    anchor = (14.5, 13.5) if seat == 1 else (48 - 14.5, 13.5)
    # Script targets only villager 1 (mover) with move(anchor) while setting positive gatherer shares.
    text = f"""
    (defrule (true) =>
      (set-strategic-number sn-food-gatherer-percentage 60)
      (set-strategic-number sn-wood-gatherer-percentage 40)
      (set-strategic-number sn-gold-gatherer-percentage 0)
      (set-strategic-number sn-stone-gatherer-percentage 0)
      {_point_goals(anchor)}
      (up-full-reset-search)
      (up-find-local c: villager c: 2)
      (up-set-target-object search-local c: 1)
      (up-get-object-data 0 61)
      (disable-self))
    (defrule (true) =>
      (up-full-reset-search)
      (up-add-object-by-id search-local g: 61)
      (up-remove-objects search-local object-data-action != -1)
      (up-target-point 50 action-move -1 -1))
    """
    w, ai, workers, _, _, at = _crowded_scene(
        seat, text, book=book,
        crew=[(14.5, 13.5), (14.95, 13.5)], auto_gather=mode, allow_approximate=True,
    )
    blocker, mover = workers
    # Keep blocker legally stationed at anchor with an external guard order so mover stalls on Scan 0.
    assert w.issue({seat: (Order(blocker, "guard"),)})[0][2] == ""
    _, batch0, rows0 = _scan_once(w, ai, seat)
    assert batch0 == (Order(mover, "move", point=anchor),), batch0
    assert rows0[0][2] == ""
    w.step()
    w.step()
    # Mover had zero displacement and returned to idle at the same accepted command serial.
    assert w.units[mover].order.verb == "idle"
    assert dist(w.units[mover].pos, at(14.95, 13.5)) <= 1e-8
    serial0 = dict((u, (n, t)) for u, n, t in w.observe(seat).commands)[mover]
    assert serial0 == (1, 0)

    if snapshot:
        options = dict(classes=host_snapshot.CLASSES, derived=host_snapshot.DERIVED,
                       inputs={"world": w.rules, **host_snapshot.named_inputs(seat, ai)})
        table = json.loads(codec.encode(graph.dump([w, ai], **options)))
        w, ai = graph.load(table, **options)

    if clear_peer:
        far = at(14.5, 10.5)
        assert w.issue({seat: (Order(blocker, "move", point=far),)})[0][2] == ""
        w.step()
        w.step()
        # Blocker cleared anchor (> 0.5 tiles away); mover stayed idle with unchanged serial.
        assert dist(w.units[blocker].pos, anchor) > 0.6
        assert dict((u, (n, t)) for u, n, t in w.observe(seat).commands)[mover] == serial0

    # Same public World branch check: direct World.issue of the original move when peer cleared.
    w_probe = deepcopy(w)
    assert w_probe.issue({seat: (Order(mover, "move", point=anchor),)})[0][2] == ""
    w_probe.step()
    w_probe.step()
    probe_pos = w_probe.units[mover].pos

    _, batch1, rows1 = _scan_once(w, ai, seat)
    assisted1 = frozenset(ai.assisted)
    stalled_after_scan1 = "stalled_moves" in ai.state.memory
    w.step()
    w.step()
    mover_pos_after = w.units[mover].pos
    return dict(
        w=w, ai=ai, blocker=blocker, mover=mover, anchor=anchor, at=at,
        batch1=batch1, rows1=rows1, assisted1=assisted1,
        stalled_after_scan1=stalled_after_scan1,
        probe_pos=probe_pos, mover_pos_after=mover_pos_after,
        checksum=w.checksum(), events=w.events, totals=w.players[seat].totals,
    )


class DynamicObstacleReverificationTests(unittest.TestCase):
    """Old zero-progress evidence applies only while the relevant visible environment still holds."""

    @mirrored
    def test_p2_peer_leaves_executes_move_while_staying_peer_still_yields_to_gather(self, seat):
        for mode in (True, SHARES):
            for book_kind, base in (("new", None), ("legacy", legacy())):
                with self.subTest(mode=mode, book=book_kind):
                    # Positive branch (peer leaves): mover's command serial is unchanged, yet move executes.
                    cleared = _p2_peer_branch_play(seat, mode=mode, base=base, clear_peer=True)
                    mover, anchor = cleared["mover"], cleared["anchor"]
                    self.assertLess(dist(cleared["probe_pos"], anchor), 1e-6)
                    self.assertEqual(cleared["batch1"], (Order(mover, "move", point=anchor),))
                    self.assertNotIn(mover, cleared["assisted1"])
                    self.assertFalse(cleared["stalled_after_scan1"])
                    self.assertLess(dist(cleared["mover_pos_after"], anchor), 1e-6)

                    # Negative/control branch (peer stays): original gather rescue still holds and delivers.
                    stayed = _p2_peer_branch_play(seat, mode=mode, base=base, clear_peer=False)
                    self.assertGreater(dist(stayed["probe_pos"], anchor), 0.4)
                    self.assertEqual(len(stayed["batch1"]), 1)
                    self.assertEqual(stayed["batch1"][0].verb, "gather")
                    self.assertIn(stayed["mover"], stayed["assisted1"])
                    _run_controller(stayed["w"], stayed["ai"], seat, 45)
                    self.assertGreater(sum(stayed["w"].players[seat].totals.get("delivered", (0,) * 4)), 0)

    @mirrored
    def test_populated_stalled_moves_and_adjacent_helper_reverify_on_peer_leave_retire_board_or_enemy(self, seat):
        anchor = (14.5, 13.5) if seat == 1 else (48 - 14.5, 13.5)
        # Script issues move(anchor) to mover (villager 1) even while harvesting an adjacent food node.
        text = f"""
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 100)
          {_point_goals(anchor)}
          (up-full-reset-search)
          (up-find-local c: villager c: 2)
          (up-set-target-object search-local c: 1)
          (up-get-object-data 0 61)
          (disable-self))
        (defrule (true) =>
          (up-full-reset-search)
          (up-add-object-by-id search-local g: 61)
          (up-target-point 50 action-move -1 -1))
        """
        w, ai, workers, _, _, at = _crowded_scene(
            seat, text, crew=[(14.5, 13.5), (14.95, 13.5)],
            nodes={"food": ("food", (14.95, 14.3), 400)}, auto_gather=SHARES, allow_approximate=True,
        )
        blocker, mover = workers
        self.assertEqual(w.issue({seat: (Order(blocker, "guard"),)})[0][2], "")
        # Scan 0: mover tries move(anchor), stalls back to idle.
        _scan_once(w, ai, seat)
        w.step()
        w.step()
        # Scan 1: mover is promoted to stalled_moves AND assigned helper/gather on the adjacent food node
        # without moving from (14.95, 13.5).
        _, batch1, _ = _scan_once(w, ai, seat)
        self.assertEqual(batch1[0].verb, "gather")
        self.assertIn(mover, ai.assisted)
        self.assertIn("stalled_moves", ai.state.memory)
        w.step()
        w.step()
        self.assertEqual(w.units[mover].order.verb, "gather")
        self.assertLess(dist(w.units[mover].pos, at(14.95, 13.5)), 1e-6)

        # Branch A: blocker stays -> Scan 2 keeps mover on helper/gather without cancelling it.
        w_stay, ai_stay = deepcopy((w, ai))
        _, batch_stay, _ = _scan_once(w_stay, ai_stay, seat)
        self.assertEqual(batch_stay, ())
        self.assertEqual(w_stay.units[mover].order.verb, "gather")

        # Branch B: external move clears blocker -> Scan 2 drops stalled_moves and lets move(anchor) run!
        w_move, ai_move = deepcopy((w, ai))
        self.assertEqual(w_move.issue({seat: (Order(blocker, "move", point=at(14.5, 10.5)),)})[0][2], "")
        w_move.step()
        w_move.step()
        _, batch_move, _ = _scan_once(w_move, ai_move, seat)
        self.assertEqual(batch_move, (Order(mover, "move", point=anchor),))
        self.assertNotIn("stalled_moves", ai_move.state.memory)
        w_move.step()
        w_move.step()
        self.assertLess(dist(w_move.units[mover].pos, anchor), 1e-6)

        # Branch C: external retire removes blocker -> mover moves to anchor!
        w_ret, ai_ret = deepcopy((w, ai))
        self.assertEqual(w_ret.issue({seat: (Order(blocker, "retire"),)})[0][2], "")
        w_ret.step()
        _, batch_ret, _ = _scan_once(w_ret, ai_ret, seat)
        self.assertEqual(batch_ret, (Order(mover, "move", point=anchor),))
        w_ret.step()
        w_ret.step()
        self.assertLess(dist(w_ret.units[mover].pos, anchor), 1e-6)

        # Branch D: blocker garrisons into own TC -> mover moves to anchor!
        w_gar, ai_gar = deepcopy((w, ai))
        tc = next(u.id for u in w_gar.units.values() if u.owner == seat and u.kind == "town_center")
        self.assertEqual(w_gar.issue({seat: (Order(blocker, "board", tc),)})[0][2], "")
        for _ in range(16):
            w_gar.step()
            if w_gar.units[blocker].inside:
                break
        self.assertTrue(w_gar.units[blocker].inside)
        _, batch_gar, _ = _scan_once(w_gar, ai_gar, seat)
        self.assertEqual(batch_gar, (Order(mover, "move", point=anchor),))
        w_gar.step()
        w_gar.step()
        self.assertLess(dist(w_gar.units[mover].pos, anchor), 1e-6)

        # Branch E: blocker retires AND an enemy villager stands on anchor -> enemy never triggers own crowding.
        w_foe, ai_foe = deepcopy((w, ai))
        self.assertEqual(w_foe.issue({seat: (Order(blocker, "retire"),)})[0][2], "")
        w_foe.step()
        w_foe.spawn(3 - seat, "villager", anchor)
        _, batch_foe, _ = _scan_once(w_foe, ai_foe, seat)
        self.assertEqual(batch_foe, (Order(mover, "move", point=anchor),))
        self.assertNotIn(mover, ai_foe.assisted)

    @mirrored
    def test_dynamic_building_wall_tree_gate_and_straight_path_obstacles(self, seat):
        # 1) Own building destroyed/retired (building_edge target opens).
        inside_house = (14.5, 13.5) if seat == 1 else (48 - 14.5, 13.5)
        w, ai, workers, _, _, at = _crowded_scene(
            seat, _idle_move_script(inside_house), crew=[(15.5, 13.5)], auto_gather=SHARES)
        mover = workers[0]
        house = w.spawn(seat, "house", at(14, 14))
        _scan_once(w, ai, seat)
        w.step()
        w.step()
        self.assertEqual(w.units[mover].order.verb, "idle")
        self.assertLess(dist(w.units[mover].pos, at(15.5, 13.5)), 1e-8)

        w_stay, ai_stay = deepcopy((w, ai))
        _, b_stay, _ = _scan_once(w_stay, ai_stay, seat)
        self.assertEqual(b_stay[0].verb, "gather")
        self.assertIn(mover, ai_stay.assisted)

        w_clear, ai_clear = deepcopy((w, ai))
        self.assertEqual(w_clear.issue({seat: (Order(house, "retire"),)})[0][2], "")
        w_clear.step()
        _, b_clear, _ = _scan_once(w_clear, ai_clear, seat)
        self.assertEqual(b_clear, (Order(mover, "move", point=inside_house),))
        for _ in range(6):
            w_clear.step()
        self.assertLess(dist(w_clear.units[mover].pos, inside_house), 1e-6)

        # 2) Own wall blocking a closer TC perimeter cell is retired while peer still guards the farther cell.
        tc_inner = at(11.5, 14.2)
        target_mover_script = lambda dest, idx=1: f"""
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 60)
          (set-strategic-number sn-wood-gatherer-percentage 40)
          {_point_goals(dest)}
          (up-full-reset-search)
          (up-find-local c: villager c: 4)
          (up-set-target-object search-local c: {idx})
          (up-get-object-data 0 61)
          (disable-self))
        (defrule (true) =>
          (up-full-reset-search)
          (up-add-object-by-id search-local g: 61)
          (up-remove-objects search-local object-data-action != -1)
          (up-target-point 50 action-move -1 -1))
        """
        w2, ai2, workers2, _, _, _ = _crowded_scene(
            seat, target_mover_script(tc_inner), crew=[(12.5, 15.5), (12.5, 15.05)], auto_gather=SHARES)
        peer2, mover2 = workers2
        wall2 = w2.spawn(seat, "wall", at(12.5, 14.5))
        self.assertEqual(w2.issue({seat: (Order(peer2, "guard"),)})[0][2], "")
        _scan_once(w2, ai2, seat)
        w2.step()
        w2.step()
        self.assertEqual(w2.units[mover2].order.verb, "idle")
        self.assertLess(dist(w2.units[mover2].pos, at(12.5, 15.05)), 1e-8)

        w2_stay, ai2_stay = deepcopy((w2, ai2))
        _, b2_stay, _ = _scan_once(w2_stay, ai2_stay, seat)
        self.assertEqual(b2_stay[0].verb, "gather")
        self.assertIn(mover2, ai2_stay.assisted)

        w2_clear, ai2_clear = deepcopy((w2, ai2))
        self.assertEqual(w2_clear.issue({seat: (Order(wall2, "retire"),)})[0][2], "")
        w2_clear.step()
        _, b2_clear, _ = _scan_once(w2_clear, ai2_clear, seat)
        self.assertEqual(b2_clear, (Order(mover2, "move", point=tc_inner),))
        w2_clear.step()
        w2_clear.step()
        self.assertLess(dist(w2_clear.units[mover2].pos, at(12.5, 14.5)), 1e-6)

        # 3) Blocking tree (blocks=True) on closer TC perimeter cell: stays -> gather; chopped -> move executes.
        w3, ai3, workers3, nodes3, _, _ = _crowded_scene(
            seat, target_mover_script(tc_inner),
            crew=[(12.5, 15.5), (12.5, 15.05), (13.5, 14.5)],
            nodes={
                "food": ("food", (12.5, 16.5), 400),
                "wood": ("wood", (16.5, 16.5), 400),
                "tree": ("wood", (12.5, 14.5), 2, True),
            },
            auto_gather=SHARES,
        )
        peer3, mover3, chopper3 = workers3
        self.assertEqual(w3.issue({seat: (Order(peer3, "guard"), Order(chopper3, "guard"))})[0][2], "")
        _scan_once(w3, ai3, seat)
        w3.step()
        w3.step()
        self.assertEqual(w3.units[mover3].order.verb, "idle")
        self.assertLess(dist(w3.units[mover3].pos, at(12.5, 15.05)), 1e-8)

        w3_stay, ai3_stay = deepcopy((w3, ai3))
        _, b3_stay, _ = _scan_once(w3_stay, ai3_stay, seat)
        self.assertEqual(b3_stay[0].verb, "gather")
        self.assertIn(mover3, ai3_stay.assisted)

        w3_clear, ai3_clear = deepcopy((w3, ai3))
        self.assertEqual(w3_clear.issue({seat: (Order(chopper3, "gather", nodes3["tree"]),)})[0][2], "")
        for _ in range(30):
            w3_clear.step()
            if w3_clear.nodes[nodes3["tree"]].amount == 0:
                break
        self.assertEqual(w3_clear.nodes[nodes3["tree"]].amount, 0)
        # Move chopper away from the newly cleared cell while peer3 still guards (12.5, 15.5).
        self.assertEqual(w3_clear.issue({seat: (Order(chopper3, "move", point=at(16.5, 14.5)),)})[0][2], "")
        for _ in range(8):
            w3_clear.step()
        _, b3_clear, _ = _scan_once(w3_clear, ai3_clear, seat)
        self.assertEqual(b3_clear, (Order(mover3, "move", point=tc_inner),))
        w3_clear.step()
        w3_clear.step()
        self.assertLess(dist(w3_clear.units[mover3].pos, at(12.5, 14.5)), 1e-6)

        # 4) Dynamic wall placed between mover and crowded dest breaks routes.straight -> A* walks around!
        diag_dest = at(14.8, 13.8)
        w4, ai4, workers4, _, _, _ = _crowded_scene(
            seat, target_mover_script(diag_dest), crew=[(14.8, 13.8), (15.1, 14.2)], auto_gather=SHARES)
        peer4, mover4 = workers4
        self.assertEqual(w4.issue({seat: (Order(peer4, "guard"),)})[0][2], "")
        _scan_once(w4, ai4, seat)
        w4.step()
        w4.step()
        self.assertEqual(w4.units[mover4].order.verb, "idle")
        self.assertLess(dist(w4.units[mover4].pos, at(15.1, 14.2)), 1e-8)

        w4_stay, ai4_stay = deepcopy((w4, ai4))
        _, b4_stay, _ = _scan_once(w4_stay, ai4_stay, seat)
        self.assertEqual(b4_stay[0].verb, "gather")
        self.assertIn(mover4, ai4_stay.assisted)

        w4_wall, ai4_wall = deepcopy((w4, ai4))
        w4_wall.spawn(seat, "wall", at(14.5, 14.5))
        _, b4_wall, _ = _scan_once(w4_wall, ai4_wall, seat)
        self.assertEqual(b4_wall, (Order(mover4, "move", point=diag_dest),))
        w4_wall.step()
        w4_wall.step()
        self.assertGreater(dist(w4_wall.units[mover4].pos, at(15.1, 14.2)), 0.3)

        # 5) Own gate unlocked (building_edge -> open ground when unlocked).
        raw_rules = RULES.export()
        raw_rules["types"]["gate"] = dict(raw_rules["types"]["wall"])
        gate_rules = Rules.from_dict(raw_rules)
        gate_book = _arrival_book()
        gate_book["systems"]["relations"] = {"gates": ["gate"]}
        gate_pt = at(14.5, 13.5)
        w5, ai5, workers5, _, _, _ = _crowded_scene(
            seat, _idle_move_script(gate_pt), book=gate_book,
            crew=[(15.5, 13.5)], auto_gather=SHARES, rules=gate_rules)
        mover5 = workers5[0]
        gate5 = w5.spawn(seat, "gate", gate_pt)
        self.assertEqual(w5.issue({seat: (Order(gate5, "gate_lock"),)})[0][2], "")
        w5.step()
        _scan_once(w5, ai5, seat)
        w5.step()
        w5.step()
        self.assertEqual(w5.units[mover5].order.verb, "idle")

        w5_locked, ai5_locked = deepcopy((w5, ai5))
        _, b5_locked, _ = _scan_once(w5_locked, ai5_locked, seat)
        self.assertEqual(b5_locked[0].verb, "gather")
        self.assertIn(mover5, ai5_locked.assisted)

        w5_open, ai5_open = deepcopy((w5, ai5))
        self.assertEqual(w5_open.issue({seat: (Order(gate5, "gate_unlock"),)})[0][2], "")
        w5_open.step()
        _, b5_open, _ = _scan_once(w5_open, ai5_open, seat)
        self.assertEqual(b5_open, (Order(mover5, "move", point=gate_pt),))
        for _ in range(6):
            w5_open.step()
        self.assertLess(dist(w5_open.units[mover5].pos, gate_pt), 1e-6)

        # 6) Non-blocking wood node (blocks=False) on crowded open destination: stays -> gather; peer leaves -> move.
        wood_pt = at(14.5, 13.5)
        w6, ai6, workers6, _, _, _ = _crowded_scene(
            seat, target_mover_script(wood_pt),
            crew=[(14.5, 13.5), (14.95, 13.5)],
            nodes={
                "food": ("food", (12.5, 16.5), 400),
                "wood": ("wood", (14.5, 13.5), 400, False),
            },
            auto_gather=SHARES,
        )
        peer6, mover6 = workers6
        self.assertEqual(w6.issue({seat: (Order(peer6, "guard"),)})[0][2], "")
        _scan_once(w6, ai6, seat)
        w6.step()
        w6.step()
        self.assertEqual(w6.units[mover6].order.verb, "idle")

        w6_stay, ai6_stay = deepcopy((w6, ai6))
        _, b6_stay, _ = _scan_once(w6_stay, ai6_stay, seat)
        self.assertEqual(b6_stay[0].verb, "gather")
        self.assertIn(mover6, ai6_stay.assisted)

        w6_clear, ai6_clear = deepcopy((w6, ai6))
        self.assertEqual(w6_clear.issue({seat: (Order(peer6, "move", point=at(14.5, 10.5)),)})[0][2], "")
        w6_clear.step()
        w6_clear.step()
        _, b6_clear, _ = _scan_once(w6_clear, ai6_clear, seat)
        self.assertEqual(b6_clear, (Order(mover6, "move", point=wood_pt),))
        w6_clear.step()
        w6_clear.step()
        self.assertLess(dist(w6_clear.units[mover6].pos, wood_pt), 1e-6)

        # 7) Non-blocking wood on closer TC perimeter cell with peer1 leaving while peer2 stays on farther cell:
        #    uncertain wood ambiguity must NOT falsely assume the wood blocks and hijack mover!
        w7, ai7, workers7, _, _, _ = _crowded_scene(
            seat, target_mover_script(tc_inner, idx=2),
            crew=[(12.5, 14.5), (12.5, 15.5), (12.5, 15.05)],
            nodes={
                "food": ("food", (12.5, 16.5), 400),
                "wood": ("wood", (12.5, 14.5), 400, False),
            },
            auto_gather=SHARES,
        )
        peer7a, peer7b, mover7 = workers7
        self.assertEqual(w7.issue({seat: (Order(peer7a, "guard"), Order(peer7b, "guard"))})[0][2], "")
        _scan_once(w7, ai7, seat)
        w7.step()
        w7.step()
        self.assertEqual(w7.units[mover7].order.verb, "idle")
        # Move peer7a away from the closer wood cell while peer7b stays on (12.5, 15.5).
        self.assertEqual(w7.issue({seat: (Order(peer7a, "move", point=at(16.5, 14.5)),)})[0][2], "")
        w7.step()
        w7.step()
        _, b7, _ = _scan_once(w7, ai7, seat)
        self.assertEqual(b7, (Order(mover7, "move", point=tc_inner),))
        w7.step()
        w7.step()
        self.assertLess(dist(w7.units[mover7].pos, at(12.5, 14.5)), 1e-6)

        # 8) Unproven arrival configuration (book omits systems.arrival while World enables it):
        #    cannot reliably prove move is still zero-progress -> preserve the legal script move!
        anchor8 = at(14.5, 13.5)
        w8_book = _arrival_book()
        w8 = World(Grid.plain(48, 30), [Slot(1, stock=(200, 200, 100, 150), facing=1),
                                        Slot(2, stock=(200, 200, 100, 150), facing=-1)],
                   rules=RULES, hz=2, trace=True, limit_s=600, systems=w8_book["systems"])
        home8 = at(10, 15)
        w8.spawn(seat, "town_center", home8)
        w8.spawn(3 - seat, "town_center", at(42, 24))
        peer8 = w8.spawn(seat, "villager", anchor8)
        mover8 = w8.spawn(seat, "villager", at(14.95, 13.5))
        w8.resource("food", at(12.5, 16.5), 400)
        ai8 = HostController(
            script(target_mover_script(anchor8)),
            Seat(seat, w8.grid.rows, {seat: home8, 3 - seat: at(42, 24)}, facing=1 if seat == 1 else -1),
            rules=RULES, book=openings(), auto_gather=SHARES, allow_approximate=True,
        )
        self.assertEqual(w8.issue({seat: (Order(peer8, "guard"),)})[0][2], "")
        _scan_once(w8, ai8, seat)
        w8.step()
        w8.step()
        _, b8, _ = _scan_once(w8, ai8, seat)
        self.assertEqual(b8, (Order(mover8, "move", point=anchor8),))
        self.assertNotIn(mover8, ai8.assisted)
        self.assertNotIn("stalled_moves", ai8.state.memory)

    @mirrored
    def test_save_restore_and_short_branches_agree_when_obstacle_clears_or_persists(self, seat):
        for clear_peer in (True, False):
            with self.subTest(clear_peer=clear_peer):
                live = _p2_peer_branch_play(seat, mode=SHARES, clear_peer=clear_peer, snapshot=False)
                restored = _p2_peer_branch_play(seat, mode=SHARES, clear_peer=clear_peer, snapshot=True)
                self.assertEqual(restored["batch1"], live["batch1"])
                self.assertEqual(restored["assisted1"], live["assisted1"])
                self.assertEqual(restored["mover_pos_after"], live["mover_pos_after"])
                self.assertEqual(restored["checksum"], live["checksum"])
                self.assertEqual(restored["events"], live["events"])
                self.assertEqual(restored["totals"], live["totals"])
                if clear_peer:
                    self.assertLess(dist(restored["mover_pos_after"], restored["anchor"]), 1e-6)
                else:
                    self.assertEqual(restored["batch1"][0].verb, "gather")

        # Also snapshot AFTER stalled_moves is already populated, then branch into cleared vs persisted.
        anchor = (14.5, 13.5) if seat == 1 else (48 - 14.5, 13.5)
        mover_only = f"""
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 100)
          {_point_goals(anchor)}
          (up-full-reset-search)
          (up-find-local c: villager c: 2)
          (up-set-target-object search-local c: 1)
          (up-get-object-data 0 61)
          (disable-self))
        (defrule (true) =>
          (up-full-reset-search)
          (up-add-object-by-id search-local g: 61)
          (up-target-point 50 action-move -1 -1))
        """
        w, ai, workers, _, _, at = _crowded_scene(
            seat, mover_only, crew=[(14.5, 13.5), (14.95, 13.5)],
            nodes={"food": ("food", (14.95, 14.3), 400)}, auto_gather=SHARES)
        blocker, mover = workers
        self.assertEqual(w.issue({seat: (Order(blocker, "guard"),)})[0][2], "")
        _scan_once(w, ai, seat)
        w.step()
        w.step()
        _scan_once(w, ai, seat)  # populates stalled_moves and assigns mover to adjacent food
        self.assertIn("stalled_moves", ai.state.memory)
        w.step()
        w.step()
        options = dict(classes=host_snapshot.CLASSES, derived=host_snapshot.DERIVED,
                       inputs={"world": w.rules, **host_snapshot.named_inputs(seat, ai)})
        table = json.loads(codec.encode(graph.dump([w, ai], **options)))
        for clear_peer in (True, False):
            w_live, ai_live = deepcopy((w, ai))
            w_save, ai_save = graph.load(table, **options)
            results = []
            for cw, cai in ((w_live, ai_live), (w_save, ai_save)):
                if clear_peer:
                    self.assertEqual(cw.issue({seat: (Order(blocker, "move", point=at(14.5, 10.5)),)})[0][2], "")
                    cw.step()
                    cw.step()
                _, batch, _ = _scan_once(cw, cai, seat)
                cw.step()
                cw.step()
                results.append((batch, cw.checksum(), cw.events, cw.units[mover].pos))
            self.assertEqual(results[0], results[1])
            if clear_peer:
                self.assertEqual(results[0][0], (Order(mover, "move", point=anchor),))
                self.assertLess(dist(results[0][3], anchor), 1e-6)
            else:
                self.assertEqual(results[0][0], ())
                self.assertEqual(w_live.units[mover].order.verb, "gather")

    @mirrored
    def test_every_tick_genuine_short_move_never_creates_false_stalled_proof(self, seat):
        """A genuine move scanned every tick clears move_watch once real displacement happens."""
        dest = (15.0, 13.5) if seat == 1 else (48 - 15.0, 13.5)
        text = f"""
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 100)
          {_point_goals(dest)}
          (up-full-reset-search)
          (up-find-local c: villager c: 1)
          (up-target-point 50 action-move -1 -1)
          (disable-self))
        """
        w, ai, workers, _, _, _ = _crowded_scene(
            seat, text, crew=[(14.5, 13.5)], auto_gather=SHARES)
        mover = workers[0]
        # Scan every single tick (every=1) while mover walks 0.5 tiles (2 movement ticks + 1 arrival tick).
        for tick in range(3):
            _scan_once(w, ai, seat)
            self.assertNotIn("stalled_moves", ai.state.memory)
            w.step()
        self.assertLess(dist(w.units[mover].pos, dest), 1e-6)
        self.assertEqual(w.units[mover].order.verb, "idle")
        # Even at the scan right after arrival, move_watch was cleared on real displacement (no stalled_moves).
        _scan_once(w, ai, seat)
        self.assertNotIn("stalled_moves", ai.state.memory)

    @mirrored
    def test_hidden_fog_obstacles_never_change_move_reverification(self, seat):
        """A fogged enemy building unseen by this seat cannot leak into zero-progress re-verification."""
        anchor = (14.5, 13.5) if seat == 1 else (48 - 14.5, 13.5)
        w, ai, workers, _, _, at = _crowded_scene(
            seat, _idle_move_script(anchor), crew=[(14.5, 13.5), (14.95, 13.5)], auto_gather=SHARES)
        blocker, mover = workers
        self.assertEqual(w.issue({seat: (Order(blocker, "guard"),)})[0][2], "")
        _scan_once(w, ai, seat)
        w.step()
        w.step()

        w_fog, ai_fog = deepcopy((w, ai))
        # Spawn hidden enemy structures well outside seat's sight.
        w_fog.spawn(3 - seat, "wall", at(38.5, 5.5))
        w_fog.spawn(3 - seat, "house", at(38, 8))
        self.assertEqual(w.observe(seat), w_fog.observe(seat))
        _, b_base, _ = _scan_once(w, ai, seat)
        _, b_fog, _ = _scan_once(w_fog, ai_fog, seat)
        self.assertEqual(b_base, b_fog)
        self.assertEqual(ai.assisted, ai_fog.assisted)


def _target_mover_script(dest, *, idx=1, filter_idle=True):
    filt = "(up-remove-objects search-local object-data-action != -1)" if filter_idle else ""
    return f"""
    (defrule (true) =>
      (set-strategic-number sn-food-gatherer-percentage 60)
      (set-strategic-number sn-wood-gatherer-percentage 40)
      (set-strategic-number sn-gold-gatherer-percentage 0)
      (set-strategic-number sn-stone-gatherer-percentage 0)
      {_point_goals(dest)}
      (up-full-reset-search)
      (up-find-local c: villager c: 4)
      (up-set-target-object search-local c: {idx})
      (up-get-object-data 0 61)
      (disable-self))
    (defrule (true) =>
      (up-full-reset-search)
      (up-add-object-by-id search-local g: 61)
      {filt}
      (up-target-point 50 action-move -1 -1))
    """


def _p2_tree_replacement_branch_play(seat, *, mode=SHARES, base=None, replacement="nonblocking",
                                     after_populated=False, snapshot=False):
    """Issue #108 P2 reproducer: blocking tree chopped and replaced on the exact same cell.

    ``replacement`` is one of:
    - ``"nonblocking"``: chop blocking tree to 0, spawn non-blocking wood (blocks=False) on same cell.
    - ``"blocking"``: chop blocking tree to 0, spawn another real blocking tree (blocks=True) on same cell.
    - ``"cleared"``: chop blocking tree to 0 with no replacement.
    - ``"partial_chop"``: partially harvest original blocking tree (amount > 0, same node identity).
    - ``"stay"``: original blocking tree untouched.
    """
    book = _arrival_book(base)
    tc_inner = (11.5, 14.2) if seat == 1 else (48 - 11.5, 14.2)
    nodes = {
        "food": ("food", (12.5, 15.8) if after_populated else (12.5, 16.5), 400),
        "wood": ("wood", (16.5, 16.5), 400),
        "tree": ("wood", (12.5, 14.5), 20 if replacement == "partial_chop" else 2, True),
    }
    w, ai, workers, node_ids, _, at = _crowded_scene(
        seat,
        _target_mover_script(tc_inner, idx=1, filter_idle=not after_populated),
        book=book,
        crew=[(12.5, 15.5), (12.5, 15.05), (13.5, 14.5)],
        nodes=nodes,
        auto_gather=mode,
        allow_approximate=True,
    )
    peer, mover, chopper = workers
    assert w.issue({seat: (Order(peer, "guard"), Order(chopper, "guard"))})[0][2] == ""
    _, batch0, rows0 = _scan_once(w, ai, seat)
    assert batch0 == (Order(mover, "move", point=tc_inner),), batch0
    assert rows0[0][2] == ""
    w.step()
    w.step()
    assert w.units[mover].order.verb == "idle"
    assert dist(w.units[mover].pos, at(12.5, 15.05)) <= 1e-8
    serial0 = dict((u, (n, t)) for u, n, t in w.observe(seat).commands)[mover]
    assert serial0 == (1, 0)

    if after_populated:
        # Promote edge_tree into stalled_moves and assign mover to the adjacent food node without moving.
        _, pre_batch, _ = _scan_once(w, ai, seat)
        assert len(pre_batch) == 1 and pre_batch[0].verb == "gather", pre_batch
        assert mover in ai.assisted
        assert "stalled_moves" in ai.state.memory
        w.step()
        w.step()
        assert w.units[mover].order.verb == "gather"
        assert dist(w.units[mover].pos, at(12.5, 15.05)) <= 1e-8

    if snapshot:
        options = dict(classes=host_snapshot.CLASSES, derived=host_snapshot.DERIVED,
                       inputs={"world": w.rules, **host_snapshot.named_inputs(seat, ai)})
        table = json.loads(codec.encode(graph.dump([w, ai], **options)))
        w, ai = graph.load(table, **options)

    old_tree = node_ids["tree"]
    new_node = None
    if replacement == "partial_chop":
        assert w.issue({seat: (Order(chopper, "gather", old_tree),)})[0][2] == ""
        for _ in range(6):
            w.step()
        assert 0 < w.nodes[old_tree].amount < 20
        assert w.issue({seat: (Order(chopper, "guard"),)})[0][2] == ""
    elif replacement in ("cleared", "nonblocking", "blocking"):
        assert w.issue({seat: (Order(chopper, "gather", old_tree),)})[0][2] == ""
        for _ in range(30):
            w.step()
            if w.nodes[old_tree].amount == 0:
                break
        assert w.nodes[old_tree].amount == 0
        assert w.issue({seat: (Order(chopper, "move", point=at(16.5, 14.5)),)})[0][2] == ""
        for _ in range(8):
            w.step()
        assert w.issue({seat: (Order(chopper, "guard"),)})[0][2] == ""
        if replacement == "nonblocking":
            new_node = w.resource("wood", at(12.5, 14.5), 400, blocks=False)
        elif replacement == "blocking":
            new_node = w.resource("wood", at(12.5, 14.5), 400, blocks=True)

    serial_before = dict((u, (n, t)) for u, n, t in w.observe(seat).commands)[mover]
    if not after_populated:
        assert serial_before == serial0

    # Independent same-observation branch probe: direct World.issue of the original move.
    w_probe = deepcopy(w)
    assert w_probe.issue({seat: (Order(mover, "move", point=tc_inner),)})[0][2] == ""
    w_probe.step()
    w_probe.step()
    probe_pos = w_probe.units[mover].pos
    probe_disp = dist(probe_pos, at(12.5, 15.05))

    _, batch1, rows1 = _scan_once(w, ai, seat)
    assisted1 = frozenset(ai.assisted)
    stalled_after_scan1 = "stalled_moves" in ai.state.memory
    w.step()
    w.step()
    mover_pos1 = w.units[mover].pos
    disp1 = dist(mover_pos1, at(12.5, 15.05))

    batch2, assisted2 = (), frozenset()
    if replacement == "blocking":
        # Scan 2 should now have re-proven edge_tree against the NEW blocking tree and yield to gather.
        _, batch2, _ = _scan_once(w, ai, seat)
        assisted2 = frozenset(ai.assisted)
        w.step()
        w.step()

    audit(w)
    return dict(
        w=w, ai=ai, mover=mover, tc_inner=tc_inner, at=at, new_node=new_node,
        serial0=serial0, serial_before=serial_before,
        probe_pos=probe_pos, probe_disp=probe_disp,
        batch1=batch1, rows1=rows1, assisted1=assisted1,
        stalled_after_scan1=stalled_after_scan1,
        mover_pos1=mover_pos1, disp1=disp1,
        batch2=batch2, assisted2=assisted2,
        checksum=w.checksum(), events=w.events, totals=w.players[seat].totals,
        reconciliation=summarize(w)["reconciliation"]["errors"],
    )


class ResourceIdentityEvidenceTests(unittest.TestCase):
    """Issue #108: dynamic move proofs bind resource/node identity, blocking class, layer and era."""

    @mirrored
    def test_p2_tree_replacement_nonblocking_vs_new_blocking_vs_stay_and_partial_chop(self, seat):
        for mode in (True, SHARES):
            for book_kind, base in (("new", None), ("legacy", legacy())):
                with self.subTest(mode=mode, book=book_kind):
                    # 1) Exact P2: blocking tree chopped & replaced by non-blocking wood (new node identity).
                    nb = _p2_tree_replacement_branch_play(seat, mode=mode, base=base, replacement="nonblocking")
                    self.assertEqual(nb["reconciliation"], [])
                    self.assertEqual(nb["serial_before"], nb["serial0"])
                    self.assertAlmostEqual(nb["probe_disp"], 0.55, places=6)
                    self.assertLess(dist(nb["probe_pos"], nb["at"](12.5, 14.5)), 1e-6)
                    self.assertEqual(nb["batch1"], (Order(nb["mover"], "move", point=nb["tc_inner"]),))
                    self.assertNotIn(nb["mover"], nb["assisted1"])
                    self.assertFalse(nb["stalled_after_scan1"])
                    self.assertAlmostEqual(nb["disp1"], 0.55, places=6)
                    self.assertLess(dist(nb["mover_pos1"], nb["at"](12.5, 14.5)), 1e-6)

                    # 2) Cleared with no replacement: still preserves valid move (0.55 tiles in 2 ticks).
                    clr = _p2_tree_replacement_branch_play(seat, mode=mode, base=base, replacement="cleared")
                    self.assertEqual(clr["batch1"], (Order(clr["mover"], "move", point=clr["tc_inner"]),))
                    self.assertAlmostEqual(clr["disp1"], 0.55, places=6)

                    # 3) Replaced by ANOTHER real blocking tree: Scan 1 re-verifies (cannot trust old handle),
                    #    stalls against new tree, and Scan 2 yields to helper/gather and delivers.
                    blk = _p2_tree_replacement_branch_play(seat, mode=mode, base=base, replacement="blocking")
                    self.assertEqual(blk["reconciliation"], [])
                    self.assertLess(blk["probe_disp"], 1e-6)
                    self.assertEqual(blk["batch1"], (Order(blk["mover"], "move", point=blk["tc_inner"]),))
                    self.assertLess(blk["disp1"], 1e-6)
                    self.assertEqual(len(blk["batch2"]), 1)
                    self.assertEqual(blk["batch2"][0].verb, "gather")
                    self.assertIn(blk["mover"], blk["assisted2"])
                    _run_controller(blk["w"], blk["ai"], seat, 45)
                    self.assertGreater(sum(blk["w"].players[seat].totals.get("delivered", (0,) * 4)), 0)
                    self.assertEqual(summarize(blk["w"])["reconciliation"]["errors"], [])

                    # 4) Original blocking tree stays untouched OR only partially chopped (same handle, amount > 0):
                    #    bound edge_tree proof remains valid and immediately yields to helper/gather.
                    for kind in ("stay", "partial_chop"):
                        ctrl = _p2_tree_replacement_branch_play(seat, mode=mode, base=base, replacement=kind)
                        self.assertEqual(ctrl["reconciliation"], [])
                        self.assertEqual(len(ctrl["batch1"]), 1)
                        self.assertEqual(ctrl["batch1"][0].verb, "gather")
                        self.assertIn(ctrl["mover"], ctrl["assisted1"])

        # Populated stalled_moves + adjacent helper/gather: chopping & replacing with non-blocking wood
        # still drops the bound proof and executes the script's move cleanly; snapshot matches live.
        for rep in ("nonblocking", "blocking", "stay"):
            with self.subTest(after_populated=True, replacement=rep):
                live = _p2_tree_replacement_branch_play(
                    seat, mode=SHARES, replacement=rep, after_populated=True, snapshot=False)
                restored = _p2_tree_replacement_branch_play(
                    seat, mode=SHARES, replacement=rep, after_populated=True, snapshot=True)
                self.assertEqual(restored["batch1"], live["batch1"])
                self.assertEqual(restored["assisted1"], live["assisted1"])
                self.assertEqual(restored["mover_pos1"], live["mover_pos1"])
                self.assertEqual(restored["batch2"], live["batch2"])
                self.assertEqual(restored["checksum"], live["checksum"])
                self.assertEqual(restored["events"], live["events"])
                self.assertEqual(restored["totals"], live["totals"])
                if rep == "nonblocking":
                    self.assertEqual(live["batch1"], (Order(live["mover"], "move", point=live["tc_inner"]),))
                    self.assertAlmostEqual(live["disp1"], 0.55, places=6)
                elif rep == "stay":
                    self.assertEqual(live["batch1"], ())
                    self.assertEqual(live["w"].units[live["mover"]].order.verb, "gather")
                else:
                    self.assertEqual(live["batch1"], (Order(live["mover"], "move", point=live["tc_inner"]),))
                    self.assertEqual(live["batch2"][0].verb, "gather")

    @mirrored
    def test_open_and_edge_open_and_barrier_node_replacement_and_layer_era_boundaries(self, seat):
        # 1) "open" proof: non-blocking wood on straight line replaced by blocking tree -> A* walks around!
        diag_dest = (14.8, 13.8) if seat == 1 else (48 - 14.8, 13.8)
        w1, ai1, workers1, nodes1, _, at = _crowded_scene(
            seat, _target_mover_script(diag_dest, idx=1),
            crew=[(14.8, 13.8), (15.1, 14.2), (14.5, 15.5)],
            nodes={
                "food": ("food", (12.5, 16.5), 400),
                "wood": ("wood", (14.5, 14.5), 2, False),
            },
            auto_gather=SHARES,
        )
        peer1, mover1, chopper1 = workers1
        self.assertEqual(w1.issue({seat: (Order(peer1, "guard"), Order(chopper1, "guard"))})[0][2], "")
        _scan_once(w1, ai1, seat)
        w1.step()
        w1.step()
        self.assertEqual(w1.units[mover1].order.verb, "idle")

        # Control: non-blocking wood stays -> yields to gather.
        w1_stay, ai1_stay = deepcopy((w1, ai1))
        _, b1_stay, _ = _scan_once(w1_stay, ai1_stay, seat)
        self.assertEqual(b1_stay[0].verb, "gather")
        self.assertIn(mover1, ai1_stay.assisted)

        # Replacement: non-blocking wood chopped & replaced by blocking tree -> move preserved and routes around!
        w1_blk, ai1_blk = deepcopy((w1, ai1))
        self.assertEqual(w1_blk.issue({seat: (Order(chopper1, "gather", nodes1["wood"]),)})[0][2], "")
        for _ in range(30):
            w1_blk.step()
            if w1_blk.nodes[nodes1["wood"]].amount == 0:
                break
        self.assertEqual(w1_blk.nodes[nodes1["wood"]].amount, 0)
        self.assertEqual(w1_blk.issue({seat: (Order(chopper1, "move", point=at(16.5, 16.5)),)})[0][2], "")
        for _ in range(8):
            w1_blk.step()
        self.assertEqual(w1_blk.issue({seat: (Order(chopper1, "guard"),)})[0][2], "")
        w1_blk.resource("wood", at(14.5, 14.5), 400, blocks=True)
        _, b1_blk, _ = _scan_once(w1_blk, ai1_blk, seat)
        self.assertEqual(b1_blk, (Order(mover1, "move", point=diag_dest),))
        self.assertNotIn(mover1, ai1_blk.assisted)
        w1_blk.step()
        w1_blk.step()
        self.assertGreater(dist(w1_blk.units[mover1].pos, at(15.1, 14.2)), 0.3)

        # 2) "edge_open" proof: non-blocking wood on closer TC edge crowded by adjacent-cell scout,
        #    replaced by blocking tree -> mover walks 0.45 tiles to the open fallback perimeter cell!
        tc_inner = at(11.5, 14.2)
        w2, ai2, workers2, nodes2, _, _ = _crowded_scene(
            seat, _target_mover_script(tc_inner, idx=0),
            crew=[(12.5, 15.05), (13.5, 14.5)],
            nodes={
                "food": ("food", (12.5, 16.5), 400),
                "wood": ("wood", (12.5, 14.5), 2, False),
            },
            auto_gather=SHARES,
        )
        mover2, chopper2 = workers2
        # Scout (radius 0.35) stands in cell (13, 14) at (13.01, 14.5): dist 0.51 < 0.35 + 0.25 = 0.60,
        # crowding (12.5, 14.5) while keeping cell (12, 14) empty so a blocking tree can be placed there.
        scout2 = w2.spawn(seat, "scout", at(13.01, 14.5))
        self.assertEqual(w2.issue({seat: (Order(scout2, "guard"), Order(chopper2, "guard"))})[0][2], "")
        _scan_once(w2, ai2, seat)
        w2.step()
        w2.step()
        self.assertEqual(w2.units[mover2].order.verb, "idle")
        self.assertLess(dist(w2.units[mover2].pos, at(12.5, 15.05)), 1e-8)

        w2_stay, ai2_stay = deepcopy((w2, ai2))
        _, b2_stay, _ = _scan_once(w2_stay, ai2_stay, seat)
        self.assertEqual(b2_stay[0].verb, "gather")
        self.assertIn(mover2, ai2_stay.assisted)

        w2_blk, ai2_blk = deepcopy((w2, ai2))
        self.assertEqual(w2_blk.issue({seat: (Order(chopper2, "gather", nodes2["wood"]),)})[0][2], "")
        for _ in range(30):
            w2_blk.step()
            if w2_blk.nodes[nodes2["wood"]].amount == 0:
                break
        self.assertEqual(w2_blk.nodes[nodes2["wood"]].amount, 0)
        self.assertEqual(w2_blk.issue({seat: (Order(chopper2, "move", point=at(16.5, 14.5)),)})[0][2], "")
        for _ in range(8):
            w2_blk.step()
        self.assertEqual(w2_blk.issue({seat: (Order(chopper2, "guard"),)})[0][2], "")
        w2_blk.resource("wood", at(12.5, 14.5), 400, blocks=True)
        _, b2_blk, _ = _scan_once(w2_blk, ai2_blk, seat)
        self.assertEqual(b2_blk, (Order(mover2, "move", point=tc_inner),))
        self.assertNotIn(mover2, ai2_blk.assisted)
        w2_blk.step()
        w2_blk.step()
        self.assertLess(dist(w2_blk.units[mover2].pos, at(12.5, 15.5)), 1e-6)

        # 3) "edge_tree" barrier ("layer" mode): wide_dest is open, but a tree barrier cuts off all paths
        #    around the TC to wide_dest. Replacing a barrier tree with non-blocking wood opens the path!
        tc_north = at(10.5, 13.5)
        w3, ai3, workers3, nodes3, _, _ = _crowded_scene(
            seat, _target_mover_script(tc_north, idx=1),
            crew=[(12.5, 14.5), (12.5, 14.05), (14.5, 13.5)],
            nodes={
                "food": ("food", (12.5, 16.5), 400),
                "wood": ("wood", (16.5, 16.5), 400),
                "bar": ("wood", (12.5, 13.5), 2, True),
            },
            auto_gather=SHARES,
        )
        peer3, mover3, chopper3 = workers3
        # Wall off the west/south approach to (11.5, 12.5) so only the east corridor through (12, 13) reaches it.
        for wx, wy in ((7, 13), (7, 14), (7, 15), (7, 16), (7, 17), (12, 12), (13, 12), (14, 12), (11, 11),
                       (10, 11), (9, 11), (8, 11), (7, 11), (7, 12)):
            w3.spawn(seat, "wall", at(wx + 0.5, wy + 0.5))
        self.assertEqual(w3.issue({seat: (Order(peer3, "guard"), Order(chopper3, "guard"))})[0][2], "")
        _scan_once(w3, ai3, seat)
        w3.step()
        w3.step()
        self.assertEqual(w3.units[mover3].order.verb, "idle")
        self.assertLess(dist(w3.units[mover3].pos, at(12.5, 14.05)), 1e-8)

        w3_stay, ai3_stay = deepcopy((w3, ai3))
        _, b3_stay, _ = _scan_once(w3_stay, ai3_stay, seat)
        self.assertEqual(b3_stay[0].verb, "gather")
        self.assertIn(mover3, ai3_stay.assisted)

        w3_open, ai3_open = deepcopy((w3, ai3))
        self.assertEqual(w3_open.issue({seat: (Order(chopper3, "gather", nodes3["bar"]),)})[0][2], "")
        for _ in range(30):
            w3_open.step()
            if w3_open.nodes[nodes3["bar"]].amount == 0:
                break
        self.assertEqual(w3_open.nodes[nodes3["bar"]].amount, 0)
        self.assertEqual(w3_open.issue({seat: (Order(chopper3, "move", point=at(16.5, 13.5)),)})[0][2], "")
        for _ in range(8):
            w3_open.step()
        self.assertEqual(w3_open.issue({seat: (Order(chopper3, "guard"),)})[0][2], "")
        w3_open.resource("wood", at(12.5, 13.5), 400, blocks=False)
        _, b3_open, _ = _scan_once(w3_open, ai3_open, seat)
        self.assertEqual(b3_open, (Order(mover3, "move", point=tc_north),))
        self.assertNotIn(mover3, ai3_open.assisted)
        w3_open.step()
        w3_open.step()
        self.assertGreater(dist(w3_open.units[mover3].pos, at(12.5, 14.05)), 0.3)

        # 4) Building replacement & age/tech change invalidate prior bound evidence cleanly.
        inside_house = at(14.5, 13.5)
        w4, ai4, workers4, _, _, _ = _crowded_scene(
            seat, _idle_move_script(inside_house), crew=[(15.5, 13.5)], auto_gather=SHARES)
        mover4 = workers4[0]
        house4 = w4.spawn(seat, "house", at(14, 14))
        _scan_once(w4, ai4, seat)
        w4.step()
        w4.step()
        self.assertEqual(w4.units[mover4].order.verb, "idle")

        # 4a) House retired and replaced by a new house (new building id): old proof is dropped and re-verified.
        w4_rep, ai4_rep = deepcopy((w4, ai4))
        self.assertEqual(w4_rep.issue({seat: (Order(house4, "retire"),)})[0][2], "")
        w4_rep.step()
        w4_rep.spawn(seat, "house", at(14, 14))
        _, b4_rep, _ = _scan_once(w4_rep, ai4_rep, seat)
        self.assertEqual(b4_rep, (Order(mover4, "move", point=inside_house),))
        self.assertNotIn(mover4, ai4_rep.assisted)
        w4_rep.step()
        w4_rep.step()
        # Next scan re-proves against the new building id and yields to gather.
        _, b4_rep2, _ = _scan_once(w4_rep, ai4_rep, seat)
        self.assertEqual(b4_rep2[0].verb, "gather")

        # 4b) Age/era change (advancing to Feudal Age) invalidates prior era-bound proof and re-verifies cleanly.
        w4_era, ai4_era = deepcopy((w4, ai4))
        w4_era.players[seat].stock[0] = 600
        w4_era.spawn(seat, "mill", at(5, 10))
        w4_era.spawn(seat, "lumber_camp", at(5, 14))
        tc4 = next(u.id for u in w4_era.units.values() if u.owner == seat and u.kind == "town_center")
        self.assertEqual(w4_era.issue({seat: (Order(tc4, "research", item="feudal"),)})[0][2], "")
        for _ in range(280):
            w4_era.step()
            if w4_era.players[seat].age == 2:
                break
        self.assertEqual(w4_era.players[seat].age, 2)
        _, b4_era, _ = _scan_once(w4_era, ai4_era, seat)
        self.assertEqual(b4_era, (Order(mover4, "move", point=inside_house),))
        self.assertNotIn(mover4, ai4_era.assisted)
        w4_era.step()
        w4_era.step()
        _, b4_era2, _ = _scan_once(w4_era, ai4_era, seat)
        self.assertEqual(b4_era2[0].verb, "gather")

        # 5) Hidden fog tree replacement far outside sight never alters this seat's View or evidence.
        w5, ai5, workers5, _, _, _ = _crowded_scene(
            seat, _target_mover_script(tc_inner, idx=1),
            crew=[(12.5, 15.5), (12.5, 15.05)],
            nodes={
                "food": ("food", (12.5, 16.5), 400),
                "tree": ("wood", (12.5, 14.5), 400, True),
            },
            auto_gather=SHARES,
        )
        peer5, mover5 = workers5
        self.assertEqual(w5.issue({seat: (Order(peer5, "guard"),)})[0][2], "")
        _scan_once(w5, ai5, seat)
        w5.step()
        w5.step()
        w5_fog, ai5_fog = deepcopy((w5, ai5))
        w5_fog.resource("wood", at(38.5, 5.5), 400, blocks=True)
        w5_fog.resource("wood", at(39.5, 5.5), 400, blocks=False)
        self.assertEqual(w5.observe(seat), w5_fog.observe(seat))
        _, b5_base, _ = _scan_once(w5, ai5, seat)
        _, b5_fog, _ = _scan_once(w5_fog, ai5_fog, seat)
        self.assertEqual(b5_base, b5_fog)
        self.assertEqual(ai5.assisted, ai5_fog.assisted)

    @mirrored
    def test_legacy_unbound_proof_formats_are_safely_rejected_and_reverified(self, seat):
        tc_inner = (11.5, 14.2) if seat == 1 else (48 - 11.5, 14.2)
        w, ai, workers, _, _, at = _crowded_scene(
            seat, _target_mover_script(tc_inner, idx=1),
            crew=[(12.5, 15.5), (12.5, 15.05)],
            nodes={
                "food": ("food", (12.5, 16.5), 400),
                "wood": ("wood", (12.5, 14.5), 400, False),
            },
            auto_gather=SHARES,
        )
        peer, mover = workers
        self.assertEqual(w.issue({seat: (Order(peer, "guard"),)})[0][2], "")
        # Run a dummy move so mover has serial (1, 0) while standing idle at (12.5, 15.05).
        self.assertEqual(w.issue({seat: (Order(mover, "move", point=at(12.5, 15.05)),)})[0][2], "")
        w.step()
        serial = dict((u, (n, t)) for u, n, t in w.observe(seat).commands)[mover]
        pos = w.units[mover].pos
        legacy_payloads = (
            # PR #107 unbound tuples
            dict(stalled_moves={mover: (pos, {tc_inner: ("edge_tree", at(12.5, 14.5), at(12.5, 15.5))}, serial)}),
            dict(stalled_moves={mover: (pos, {tc_inner: ("edge_open", at(12.5, 14.5), at(12.5, 15.5))}, serial)}),
            dict(stalled_moves={mover: (pos, {tc_inner: ("open",)}, serial)}),
            dict(stalled_moves={mover: (pos, {tc_inner: ()}, serial)}),
            # PR #100 set-based stalled_moves and 3-tuple move_watch
            dict(stalled_moves={mover: (pos, {tc_inner}, serial)},
                 move_watch={mover: (pos, tc_inner, serial)}),
        )
        for idx, injected in enumerate(legacy_payloads):
            with self.subTest(case=idx):
                cw, cai = deepcopy((w, ai))
                cai.state.memory.update(deepcopy(injected))
                _, batch, _ = _scan_once(cw, cai, seat)
                self.assertEqual(batch, (Order(mover, "move", point=tc_inner),))
                self.assertNotIn(mover, cai.assisted)
                self.assertNotIn("stalled_moves", cai.state.memory)
                cw.step()
                cw.step()
                self.assertAlmostEqual(dist(cw.units[mover].pos, pos), 0.55, places=6)

    def test_wildlife_script_match_host_snapshot_and_shares_move_coexistence(self):
        """Merged main wildlife + host move evidence/shares coexist cleanly with safe save/restore."""
        combined = json.loads((Path(__file__).resolve().parents[1] / "combined.json").read_text(encoding="utf8"))
        wild_book = wildlife.opening(combined)
        noop_with_shares = """
        (defrule (true) =>
          (set-strategic-number sn-food-gatherer-percentage 60)
          (set-strategic-number sn-wood-gatherer-percentage 40)
          (set-strategic-number sn-gold-gatherer-percentage 0)
          (set-strategic-number sn-stone-gatherer-percentage 0)
          (set-strategic-number 292 6)
          (disable-self))
        (defrule (true) =>
          (up-full-reset-search)
          (up-find-local c: villager c: 10)
          (up-remove-objects search-local object-data-action != -1)
          (up-set-target-object search-local c: 0)
          (up-get-object-data 38 50)
          (up-get-object-data 39 51)
          (up-target-point 50 action-move -1 -1))
        """
        pack = Package(MappingSource({"p.per": noop_with_shares.encode()}), "p.per")
        sched = Schedule(every=2, allow_approximate=True, auto_gather=SHARES)
        cfg = Match(limit_s=180)
        cat = Catalog(rules=STD_RULES)

        # Default opening stays wildlife-free.
        plain = ScriptMatch(cfg, {1: pack, 2: pack}, schedule=sched, catalog=cat, book=combined, seed=7)
        self.assertIsNone(plain._game._world.livestock)
        self.assertNotIn("wildlife", plain._game._world.observe(1).modules)

        # Wildlife opening runs shares + move handling + hunting/gathering and round-trips via host_snapshot.
        live = ScriptMatch(cfg, {1: pack, 2: pack}, schedule=sched, catalog=cat, book=wild_book, seed=7)
        self.assertIsNotNone(live._game._world.livestock)
        self.assertIn("wildlife", live._game._world.observe(1).modules)
        live.run(24)
        blob = host_snapshot.dumps(live)
        template = ScriptMatch(cfg, {1: pack, 2: pack}, schedule=sched, catalog=cat, book=wild_book, seed=7)
        restored = host_snapshot.loads(template, blob)
        self.assertEqual(restored._game.checksum, live._game.checksum)
        live.run(96)
        restored.run(96)
        self.assertEqual(restored._game.checksum, live._game.checksum)
        self.assertEqual(restored._game._world.checksum(), live._game._world.checksum())
        audit(live._game._world)
        self.assertEqual(summarize(live._game._world)["reconciliation"]["errors"], [])
        report = live.report()
        ref = live._game.referee_report()
        self.assertIn("wildlife", ref["systems"])
        for seat_key in ("1", "2"):
            self.assertGreater(report["scripts"][seat_key]["accepted"].get("helper/gather", 0), 0)
        self.assertGreater(
            sum(live._game._world.players[1].totals.get("delivered", (0,) * 4))
            + sum(live._game._world.players[2].totals.get("delivered", (0,) * 4)),
            0,
        )

        # Converted wildlife snapshot rejects mismatched rules fingerprint on restore.
        conv_profile = wildlife.load()
        conv_profile["provenance"] = dict(kind="converted", rules_sha256=STD_RULES.fingerprint)
        conv_book = wildlife.opening(combined, conv_profile)
        conv_live = ScriptMatch(cfg, {1: pack, 2: pack}, schedule=sched, catalog=cat, book=conv_book, seed=7)
        conv_live.run(12)
        env = json.loads(host_snapshot.dumps(conv_live))
        tampered = deepcopy(env["payload"])
        tampered["state"] = json.loads(json.dumps(tampered["state"]).replace(STD_RULES.fingerprint, "0" * 64))
        bad_raw = codec.encode({"payload": tampered, "sha256": codec.digest(tampered)})
        conv_tmpl = ScriptMatch(cfg, {1: pack, 2: pack}, schedule=sched, catalog=cat, book=conv_book, seed=7)
        with self.assertRaises(ReplayError):
            host_snapshot.loads(conv_tmpl, bad_raw)


@unittest.skipUnless(LIBRARY, "set SIM_NATIVE_LIBRARY to a library built from sim/native")
class NativeMoveTests(unittest.TestCase):
    @mirrored
    def test_rust_and_python_agree_on_crowded_near_move_repair(self, seat):
        self.assertEqual(unified.provenance(LIBRARY)["library"]["problems"], [])

        def play(mode):
            anchor = (14.5, 13.5) if seat == 1 else (48 - 14.5, 13.5)
            w, ai, _, _, _, _ = _crowded_scene(
                seat, _idle_move_script(anchor), auto_gather=mode, allow_approximate=True)
            scans, accepted, rejected = _run_controller(w, ai, seat, 30)
            return scans, accepted, rejected, w.checksum(), w.players[seat].totals

        def p2_play(mode, clear_peer):
            res = _p2_peer_branch_play(seat, mode=mode, clear_peer=clear_peer)
            return (res["batch1"], res["assisted1"], res["stalled_after_scan1"],
                    res["mover_pos_after"], res["checksum"], res["events"])

        def p2_tree_play(mode, replacement):
            res = _p2_tree_replacement_branch_play(seat, mode=mode, replacement=replacement)
            return (res["batch1"], res["assisted1"], res["stalled_after_scan1"],
                    res["mover_pos1"], res["batch2"], res["assisted2"], res["checksum"], res["events"])

        for mode in (True, SHARES):
            expected = play(mode)
            with unified.use_modules(LIBRARY) as kit:
                self.assertEqual(play(mode), expected)
            report = kit.report()
            self.assertEqual({row["backend"] for name, row in report.items() if name in ("core", "command")},
                             {"rust"}, report)
            for clear_peer in (True, False):
                expected_p2 = p2_play(mode, clear_peer)
                with unified.use_modules(LIBRARY) as kit:
                    self.assertEqual(p2_play(mode, clear_peer), expected_p2)
                report = kit.report()
                self.assertEqual({row["backend"] for name, row in report.items() if name in ("core", "command")},
                                 {"rust"}, report)
            for rep in ("nonblocking", "blocking", "cleared", "stay"):
                expected_tree = p2_tree_play(mode, rep)
                with unified.use_modules(LIBRARY) as kit:
                    self.assertEqual(p2_tree_play(mode, rep), expected_tree)
                report = kit.report()
                self.assertEqual({row["backend"] for name, row in report.items() if name in ("core", "command")},
                                 {"rust"}, report)


if __name__ == "__main__":
    unittest.main()
