"""Zero-progress direct worker moves yield to positive gatherer shares; real tasks stay intact.

Every script here is a short public stand-in on public reference rules. Nothing in this file is
evidence about a third-party AI or about Build 188329.
"""
from __future__ import annotations

from copy import deepcopy
import json
from math import dist, floor
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.match import Match, openings, setup
from sim.native import unified
from sim.per import Seat, host_snapshot
from sim.per.host_controller import HostController, SHARES
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.host_probe import probe
from sim.per.language import ScriptError
from sim.per.sources import MappingSource
from sim.session import codec, graph
from sim.tests.test_gather_access import LIBRARY, legacy, mirrored
from sim.tests.test_host_vm import script

RULES = Rules.load()


def _arrival_book(base=None, **arrival):
    book = deepcopy(openings() if base is None else base)
    book.setdefault("systems", {})["arrival"] = arrival or {"crowding_radii": 3, "building_edge": True}
    return book


def _crowded_scene(seat, text, *, book=None, auto_gather=True, allow_approximate=True,
                   crew=None, nodes=None, width=48, height=30):
    """4 villagers clustered within <= 0.75 tiles of a shared point, with visible gatherable sites."""
    book = _arrival_book() if book is None else deepcopy(book)
    facing = 1 if seat == 1 else -1
    at = (lambda x, y: (x, y)) if seat == 1 else (lambda x, y: (width - x, y))
    foe = 3 - seat
    grid = Grid.plain(width, height)
    systems = book.get("systems")
    w = World(grid, [Slot(1, stock=(200, 200, 100, 150), facing=1),
                     Slot(2, stock=(200, 200, 100, 150), facing=-1)],
              rules=RULES, hz=2, trace=True, limit_s=600, systems=systems)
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
    node_ids = {k: w.resource(kind, at(*p), amt) for k, (kind, p, amt) in sites.items()}
    ai = HostController(
        script(text),
        Seat(seat, grid.rows, {seat: home, foe: at(width - 6, height - 6)}, facing=facing),
        rules=RULES, book=book, auto_gather=auto_gather, allow_approximate=allow_approximate,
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

        for mode in (True, SHARES):
            expected = play(mode)
            with unified.use_modules(LIBRARY) as kit:
                self.assertEqual(play(mode), expected)
            report = kit.report()
            self.assertEqual({row["backend"] for name, row in report.items() if name in ("core", "command")},
                             {"rust"}, report)


if __name__ == "__main__":
    unittest.main()
