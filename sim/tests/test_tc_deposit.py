"""Optional delivery on admission to an own town center. All loads are gathered."""
import os
from types import SimpleNamespace
from unittest import TestCase, skipUnless

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.harvest import Harvest, default_config
from sim.match import Match, openings
from sim.per import host_snapshot
from sim.per.host_match import Package, ScriptMatch
from sim.per.sources import MappingSource
from sim.native.command import use_commands
from sim.native.economy import use_economy
from sim.session import ReplayError, Session
from sim.studio import branch
from sim.studio.battle import Battle


LIBRARY = os.environ.get("SIM_NATIVE_TEST_LIBRARY") or os.environ.get("SIM_NATIVE_LIBRARY")


class TownCenterDepositTests(TestCase):
    def scene(self, enabled=True, *, rules=None, crew=0, person="villager", harvest=True):
        systems = {"harvest": {} if enabled is None else {"tc_deposit": enabled}}
        w = World(Grid.plain(32, 24, water_y=16), [Slot(1, stock=(49, 30, 0, 0)), Slot(2)],
                  rules=rules, systems=systems if harvest else None, hz=2)
        self.addCleanup(audit, w)
        tc = w.spawn(1, "town_center", (10, 10), garrison=crew)
        worker = w.spawn(1, person, (13.5, 11.5))
        return w, tc, worker

    def gather(self, w, worker, resource="wood"):
        node = w.resource(resource, (14, 11.5), 100)
        self.accept(w, Order(worker, "gather", w.resource_handle(1, node)))
        for _ in range(60):
            w.step()
            if w.units[worker].cargo:
                break
        unit = w.units[worker]
        self.assertEqual((unit.cargo_kind, unit.cargo), (resource, 1))
        self.assertEqual(w.counts["delivery"], 0)

    def accept(self, w, *orders):
        self.assertEqual(w.issue({1: orders}), tuple((1, order.actor, "") for order in orders))

    def board(self, w, worker, target):
        self.accept(w, Order(worker, "board", target))
        w.advance(until=w.time + 20)
        self.assertEqual(w.units[worker].inside, target)

    def held(self, w, worker):
        self.assertEqual(w.units[worker].cargo, 1)
        self.assertEqual(w.players[1].stock[1], 30)
        self.assertEqual(w.counts["delivery"], 0)
        self.assertNotIn("delivered", w.players[1].totals)

    def test_default_and_explicit_off_preserve_cargo(self):
        for attached, option in ((False, None), (True, None), (True, False)):
            with self.subTest(attached=attached, option=option):
                w, tc, worker = self.scene(option, harvest=attached)
                self.gather(w, worker)
                self.board(w, worker, tc)
                self.held(w, worker)
                if attached:
                    self.assertNotIn("tc_deposit", w.harvest.export())
                    self.assertNotIn("tc_deposit", vars(w.snapshot().harvest))

    def test_existing_drop_is_not_posted_again_on_entry(self):
        w, tc, worker = self.scene()
        self.gather(w, worker)
        self.accept(w, Order(worker, "drop"))
        for _ in range(40):
            w.step()
            if w.counts["delivery"]:
                break
        self.assertEqual(w.counts["delivery"], 1)
        self.assertEqual(w.units[worker].cargo, 0)
        self.board(w, worker, tc)
        self.assertEqual(w.counts["delivery"], 1)
        self.assertEqual(w.players[1].stock[1], 31)

    def test_only_post_once_after_success_and_keep_the_same_ledger(self):
        w, tc, worker = self.scene()
        self.gather(w, worker)
        self.accept(w, Order(worker, "board", tc))
        w.step()
        self.assertFalse(w.units[worker].inside)
        self.held(w, worker)
        w.advance(until=w.time + 10)
        events = [e for e in w.events if e["event"] in ("boarded", "delivery")]
        self.assertEqual([e["event"] for e in events], ["boarded", "delivery"])
        self.assertEqual(events[1], dict(event="delivery", tick=events[0]["tick"], actor=worker,
                                         target=tc, resource="wood", amount=1))
        self.assertEqual((w.units[worker].cargo, w.units[worker].cargo_kind), (0, ""))
        self.accept(w, Order(tc, "unload", worker))
        self.board(w, worker, tc)
        self.assertEqual(w.counts["delivery"], 1)
        self.assertEqual(w.players[1].stock[1], 31)
        self.assertEqual(w.players[1].totals["delivered"], [0, 1, 0, 0])

    def test_unaffordable_training_cannot_spend_goods_still_on_the_way(self):
        w, tc, worker = self.scene()
        self.gather(w, worker, "food")
        train = Order(tc, "train", item="villager")
        replies = w.issue({1: [Order(worker, "board", tc), train]})
        self.assertEqual({actor: why for _, actor, why in replies}, {tc: "resources", worker: ""})
        self.assertFalse(w.units[tc].queue)
        self.assertEqual(w.players[1].stock[0], 49)
        self.assertNotIn("spent", w.players[1].totals)
        w.advance(until=w.time + 10)
        self.assertEqual(w.players[1].stock[0], 50)
        self.accept(w, train)
        self.assertEqual(w.players[1].stock[0], 0)
        self.assertEqual(w.players[1].totals["spent"], [50, 0, 0, 0])

    def test_rejected_or_interrupted_boarding_does_not_post(self):
        w, tc, worker = self.scene()
        self.gather(w, worker)
        full = w.spawn(1, "town_center", (18, 5), garrison=15)
        unfinished = w.spawn(1, "town_center", (24, 5), foundation=True)
        enemy = w.spawn(2, "town_center", (29, 5))
        for target in (full, unfinished, enemy, 0):
            self.assertTrue(w.issue({1: [Order(worker, "board", target)]})[0][2])
            self.held(w, worker)
        self.accept(w, Order(worker, "board", tc))
        w.kill(w.units[tc], 0)
        w.advance(until=w.time + 10)
        self.assertFalse(w.units[worker].inside)
        self.held(w, worker)

    def test_last_slot_taken_during_approach(self):
        w, tc, worker = self.scene(crew=14)
        self.gather(w, worker)
        closer = w.spawn(1, "villager", (12.5, 9.5))
        self.accept(w, Order(worker, "board", tc), Order(closer, "board", tc))
        w.advance(until=w.time + 10)
        self.assertEqual(w.units[closer].inside, tc)
        self.assertFalse(w.units[worker].inside)
        self.assertEqual(w.counts["full"], 1)
        self.held(w, worker)

    def test_transports_other_buildings_unaccepted_loads_and_other_workers(self):
        rules = Rules.from_dict(dict(schema="sim.rules.v1", label="test limits", extends="reference",
                                     types=dict(castle=dict(accepts=["wood"]),
                                                town_center=dict(accepts=["food"]),
                                                helper=dict(hp=25, speed=.8, gathers=["wood"]))))
        for kind, person in (("castle", "villager"), ("transport", "villager"),
                             ("town_center", "villager"), ("town_center", "helper")):
            with self.subTest(kind=kind, person=person):
                chosen = rules
                if person == "helper":
                    config = rules.export()
                    config["types"]["town_center"]["accepts"] = ["wood"]
                    chosen = Rules.from_dict(config)
                w, tc, worker = self.scene(rules=chosen, person=person)
                target = tc
                if kind == "castle":
                    target = w.spawn(1, kind, (18, 8))
                elif kind == "transport":
                    target = w.spawn(1, kind, (13, 16.5))
                self.gather(w, worker)
                self.board(w, worker, target)
                self.held(w, worker)

    def test_switch_is_boolean_and_binds_harvest_state(self):
        for value in (0, 1, "true", None, {}, []):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "tc_deposit"):
                Harvest.from_settings({"tc_deposit": value})
        ordinary = Harvest(default_config())
        test = Harvest.from_settings({"tc_deposit": True})
        self.assertTrue(test.export()["tc_deposit"])
        self.assertNotEqual(ordinary.fingerprint, test.fingerprint)
        self.assertEqual(Harvest.from_state(test.export(), test.state()).checksum(), test.checksum())
        for first, second in ((ordinary, test), (test, ordinary)):
            with self.assertRaisesRegex(ValueError, "config_fingerprint"):
                first.load_state(second.state())

    def test_fork_and_studio_point_keep_the_policy_before_admission(self):
        def battle(enabled):
            w, tc, worker = self.scene(enabled)
            return Battle(SimpleNamespace(world=w, controllers={}, periods={})), tc, worker

        for option, other in ((None, True), (True, None)):
            b, tc, worker = battle(option)
            w = b.world
            self.gather(w, worker)
            self.accept(w, Order(worker, "board", tc))
            point = branch.freeze(b)
            wrong, _, _ = battle(other)
            with self.assertRaisesRegex(ReplayError, "tc_deposit"):
                branch.restore(point, wrong)
            self.assertEqual(wrong.world.tick, 0)
            fresh, _, _ = battle(option)
            restored = branch.restore(point, fresh)
            games = (w, w.fork(), restored.world)
            for game in games:
                game.advance(until=20)
                audit(game)
                self.assertEqual(game.counts["delivery"], int(bool(option)))
                self.assertEqual(game.checksum(), w.checksum())
                self.assertEqual(game.events, w.events)

    def test_per_snapshot_rejects_inconsistent_runtime_field(self):
        def match():
            package = Package(MappingSource({"test.per": b"(defrule (true) => (disable-self))"}), "test.per")
            book = openings() | {"systems": {"harvest": {"tc_deposit": True}}}
            return ScriptMatch(Match(), {1: package}, idle=(2,), book=book)
        fresh, game = match(), match()
        saved = host_snapshot.dumps(game)
        self.assertEqual(host_snapshot.dumps(host_snapshot.loads(fresh, saved)), saved)
        game._game._world.harvest.tc_deposit = False
        with self.assertRaisesRegex(ReplayError, "tc_deposit"):
            host_snapshot.loads(fresh, host_snapshot.dumps(game))

    def test_session_replays_the_recorded_commands_and_delivery(self):
        config = dict(schema="sim.scenario.v1", map=dict(width=32, height=24), hz=2,
                      slots=[dict(id=1)], systems={"harvest": {"tc_deposit": True}},
                      units=[dict(label="tc", kind="town_center", owner=1, pos=[10, 10]),
                             dict(label="v", kind="villager", owner=1, pos=[13.5, 11.5])],
                      nodes=[dict(label="n", kind="wood", pos=[14, 11.5], amount=100)],
                      orders=[dict(owner=1, actor="v", verb="gather", target="n")])
        game = Session.scenario(config)
        game.step({1: []}, ticks=10)
        tc, worker = game.observe(1).own
        self.assertGreater(worker.cargo, 0)
        game.step({1: [Order(worker.id, "board", tc.id)]}, ticks=20)
        copy = Session.loads(game.dumps())
        self.assertEqual(copy.dumps(), game.dumps())
        self.assertEqual(copy.referee_events(), game.referee_events())
        self.assertEqual(copy.observe(1).stock[1], worker.cargo)

    @skipUnless(LIBRARY, "set the native test library for command and ledger parity")
    def test_native_board_and_credit_match_python(self):
        def run():
            w, tc, worker = self.scene()
            self.gather(w, worker)
            self.board(w, worker, tc)
            audit(w)
            self.assertEqual(w.players[1].stock[1], 31)
            return w.checksum(), w.events
        expected = run()
        with use_commands(LIBRARY) as commands, use_economy(LIBRARY) as economy:
            self.assertEqual(run(), expected)
            self.assertEqual(commands.report()["native"]["board"]["accepted"], 1)
            self.assertEqual(economy.completed["post"], 1)
