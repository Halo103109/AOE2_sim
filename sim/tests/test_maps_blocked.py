"""Only a seat's memory may label the destination of a blocked event."""
import json
from types import SimpleNamespace
from unittest import TestCase

from sim.map import Grid
from sim.maps.diagnostics import (
    _Movement, _block_window, _herd_positions, _record_block, _record_blocks, _record_herds, _unit_before_tick,
)


class MovementSummaryTests(TestCase):
    def setUp(self):
        self.grid = Grid.plain(4, 2)
        self.grid.explored = ("0100", "0110")
        self.grid.set_forest({(0, 0), (1, 0)})
        other = Grid.plain(4, 2)
        other.explored = ("1111", "1111")
        self.ctrl = {1: SimpleNamespace(seat=SimpleNamespace(grid=self.grid)), 2: SimpleNamespace(grid=other)}
        self.before = {10: (1, (3.4, 1), True, "villager", 0, 0, ()),
                       20: (2, (1, 1), False, "archer", 0, 0, ())}
        self.all = _block_window(self.ctrl)
        self.tail = _block_window(self.ctrl)

    def hit(self, at, actor, dest):
        evt = dict(tick=at, actor=actor, destination=dest, event="blocked")
        windows = (self.all, self.tail) if at > 4 else (self.all,)
        _record_block(evt, self.before, self.ctrl, *windows)

    def test_no_coordinate_or_hidden_tree_in_an_actor_summary(self):
        self.hit(3, 10, (0.5, 0.5))
        self.hit(4, 10, (1.7, 0.99))
        self.hit(5, 10, (1.7, 0.99))
        self.hit(5, 20, (1.7, 0.99))
        self.hit(6, 10, (2.1, 1.2))
        a, b = self.all["seats"].values()
        self.assertEqual(a["first"], dict(tick=3, kind="villager", returning=True, destination="unexplored"))
        self.assertEqual(a["events"], 4)
        self.assertEqual(a["returning"], 4)
        self.assertEqual(a["byKind"], {"villager": 4})
        self.assertEqual(a["byDestination"], {"unexplored": 1, "knownTree": 2, "exploredOther": 1})
        self.assertEqual(b["byDestination"], {"exploredOther": 1})
        self.assertEqual(b["returning"], 0)
        self.assertEqual(self.tail["seats"][1]["events"], 2)
        self.assertEqual(self.tail["seats"][1]["first"]["tick"], 5)
        self.assertNotIn("1.7", json.dumps(self.all))
        self.assertNotIn("actor", json.dumps(self.all))

    def test_no_previous_owner_or_missing_endpoint(self):
        self.before[30] = (0, None, False, "wolf")
        self.hit(1, 30, (1, 0))
        self.hit(5, 40, (1, 0))
        self.assertEqual(self.all["unassigned"], 2)
        self.assertEqual(self.tail["unassigned"], 1)
        for point in (None, (-1, 0), (4, 0), (0, 2), (False, 0), (float("nan"), 0)):
            self.hit(6, 20, point)
        self.assertEqual(self.all["seats"][2]["byDestination"], {"unavailable": 6})
        self.assertIsNone(self.all["seats"][1]["first"])

    def test_changing_visibility_does_not_relabel_an_earlier_failure(self):
        self.hit(4, 10, (0.5, 0.5))
        self.grid.explored = ("1100", "0110")
        self.hit(5, 10, (0.5, 0.5))
        self.grid.set_forest(())
        self.hit(6, 10, (0.5, 0.5))
        row = self.all["seats"][1]
        self.assertEqual(row["byDestination"], {"exploredOther": 1, "knownTree": 1, "unexplored": 1})
        self.assertEqual(self.tail["seats"][1]["first"]["destination"], "knownTree")
        self.assertEqual(row["first"]["destination"], "unexplored")

    def prior(self, uid, point, *, seat=1, verb="move", waiting=4, path=()):
        u = SimpleNamespace(owner=seat, pos=(1, 1), returning=False, kind="archer", builders_needed=0,
                            capacity_used=0, order=SimpleNamespace(verb=verb), blocked=waiting,
                            path_goal=(*point, 0, 11), path=path)
        self.before[uid] = _unit_before_tick(u)
        u.path_goal = ()
        u.blocked = 0

    @staticmethod
    def accepted(uid, verb="move", owner=1, at=4):
        return dict(tick=at, event="accepted", actor=uid, owner=owner, verb=verb)

    @staticmethod
    def failure(uid, goal=(1.5, .5), at=5):
        return dict(tick=at, event="blocked", actor=uid, destination=goal)

    def test_same_endpoint_in_one_seat_needs_two_distinct_movers(self):
        point = (1.5, .5)
        for uid in (11, 12, 13, 14, 15):
            self.prior(uid, point)
        self.prior(20, point, seat=2)
        self.prior(16, (1.7, .5))
        events = [self.accepted(11), self.accepted(12, "gather"), self.accepted(14, owner=2),
                  self.failure(11), self.failure(13, list(point)), self.failure(12), self.failure(14),
                  self.failure(20), self.failure(15, at=6), self.failure(16, (1.7, .5))]
        _record_blocks(events, self.before, self.ctrl, self.all, self.tail)
        a, b = self.all["seats"].values()
        self.assertEqual(a["byOrder"], {"newMove": 1, "samePointRetry": 3, "other": 2})
        self.assertEqual(a["sharedMove"], dict(events=2, groups=1, maxActors=2))
        self.assertEqual(b["byOrder"], {"samePointRetry": 1})
        self.assertEqual(b["sharedMove"], dict(events=0, groups=0, maxActors=0))
        self.assertEqual(self.all, self.tail)
        self.assertNotIn("1.5", json.dumps(self.all))

    def test_stance_does_not_replace_a_move_receipt_or_break_a_retry(self):
        for uid in (11, 12, 13):
            self.prior(uid, (1.5, .5))
        batch = [self.accepted(11), self.accepted(11, "stance"),
                 self.accepted(12, "stance"), self.accepted(12), self.accepted(13, "stance")]
        batch.extend(self.failure(uid) for uid in (11, 12, 13))
        _record_blocks(batch, self.before, self.ctrl, self.all, self.tail)
        stats = self.all["seats"][1]
        self.assertEqual(stats["byOrder"], {"newMove": 2, "samePointRetry": 1})
        self.assertEqual(stats["sharedMove"], dict(events=3, groups=1, maxActors=3))
        self.assertEqual(self.all, self.tail)

    def test_one_mover_repeat_not_a_group_and_multiple_endpoints_stay_separate(self):
        for uid in range(5):
            self.prior(uid, (1.5, .5))
        events = [self.failure(0), self.failure(0)]
        _record_blocks(events, self.before, self.ctrl, self.all)
        self.assertEqual(self.all["seats"][1]["sharedMove"]["events"], 0)
        events = [self.accepted(uid) for uid in range(5)]
        events.extend(self.failure(uid, (1.5, .5) if uid < 2 else (1.6, .5)) for uid in range(5))
        _record_blocks(events, self.before, self.ctrl, self.all, self.tail)
        for window in (self.all, self.tail):
            self.assertEqual(window["seats"][1]["sharedMove"], dict(events=5, groups=2, maxActors=3))
        self.assertEqual(self.all["seats"][1]["events"], 7)
        self.assertEqual(self.tail["seats"][1]["events"], 5)

    def test_off_target_or_prior_non_move_is_not_a_move_retry(self):
        point = (1.5, .5)
        self.prior(11, point, verb="gather")
        self.prior(12, point, waiting=0)
        self.prior(13, point, path=[point])
        self.prior(14, (1.5, .4))
        self.prior(15, point)
        batch = [self.failure(i) for i in (11, 12, 13, 14, 15, 99)]
        _record_blocks(batch, self.before, self.ctrl, self.all, self.tail)
        self.assertEqual(self.all["unassigned"], 1)
        self.assertEqual(self.all["seats"][1]["byOrder"], {"samePointRetry": 1, "other": 4})
        self.assertEqual(self.all["seats"][1]["sharedMove"]["events"], 0)
        self.assertEqual(self.all, self.tail)


class TravelSummaryTests(TestCase):
    def test_negative_handles_count_requests_but_never_identify_sheep(self):
        motion = _Movement()
        def receipt(seat, actor, verb="move", event="accepted"):
            motion.command(dict(event=event, owner=seat, actor=actor, verb=verb))

        # The same handle may mean different animals for different observers.
        receipt(1, -1)
        receipt(1, -1)
        receipt(2, -1)
        receipt(1, -3, "idle")
        receipt(2, -2, event="rejected")
        receipt(2, 18)
        receipt(1, 20, "gather")
        motion.step(2, "units", 18, 0.0007)
        motion.step(2, "units", 18, 0.0017)
        self.assertEqual(motion.row(1)["livestock"], dict(orders=2, moved=0, distance=0))
        self.assertEqual(motion.row(2)["livestock"], dict(orders=1, moved=0, distance=0))
        self.assertEqual(motion.row(1)["units"], dict(orders=0, moved=0, distance=0))
        self.assertEqual(motion.row(2)["units"], dict(orders=1, moved=1, distance=0.002))

    def test_herds_follow_physical_nodes_across_capture_and_suffix(self):
        full, tail = _Movement(), _Movement()
        animals = {k: SimpleNamespace(keeper=seat, live=live)
                   for k, seat, live in ((-11, 1, True), (-12, 1, True), (-13, 0, True), (-14, 0, False))}
        nodes = {k: SimpleNamespace(pos=(0, 0)) for k in animals}
        world = SimpleNamespace(livestock=SimpleNamespace(animals=animals), nodes=nodes)
        before = _herd_positions(world)
        self.assertEqual(set(before), {-11, -12})
        nodes[-11].pos = (3, 4)
        nodes[-12].pos = (1, 0)
        animals[-11].keeper = 2
        animals[-13].keeper = 1
        before = _record_herds(world, before, full)
        self.assertEqual(full.row(1)["livestock"], dict(orders=0, moved=2, distance=6))
        self.assertEqual(full.row(2)["livestock"]["moved"], 0)
        resume, state = _Movement(), _herd_positions(world)
        nodes[-11].pos = (3, 5)
        nodes[-13].pos = (0, 0.75)
        animals[-12].keeper, animals[-12].live = 0, False
        after = _record_herds(world, before, full, tail)
        self.assertEqual(after, _record_herds(world, state, resume))
        self.assertNotIn(-12, after)
        self.assertEqual(full.row(1)["livestock"], dict(orders=0, moved=3, distance=6.75))
        self.assertEqual(tail.row(1)["livestock"], dict(orders=0, moved=1, distance=0.75))
        self.assertEqual(tail.row(2)["livestock"], dict(orders=0, moved=1, distance=1))
        for seat in (1, 2):
            self.assertEqual(tail.row(seat), resume.row(seat))
        self.assertEqual(_herd_positions(SimpleNamespace(livestock=None)), {})
