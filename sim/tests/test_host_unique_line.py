"""A civilization constant is not a global alias or permission to skip the tech tree."""
from dataclasses import replace
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from sim import Grid, Slot, World, converted
from sim.match import Match
from sim.economy import audit
from sim.per import Seat, host_snapshot
from sim.per.host_catalog import Catalog
from sim.per.host_controller import HostController
from sim.per.host_match import ScriptMatch
from sim.per.language import ScriptError
from sim.tests.test_host_civs import toy
from sim.tests.test_host_match import local
from sim.tests.test_host_vm import script


TOKEN = "my-unique-unit-line"


def registry():
    # Intentionally assign two different public barracks lines in the toy
    # registry. These are test inputs, not claims about either civilization.
    inputs = toy()
    records = inputs["civilizations"]["civilization_list"]
    records[1].update(unique_unit_id=74, unique_unit_line=-296)
    records[7].update(unique_unit_id=93, unique_unit_line=-295)
    return Catalog(**inputs)


def setup(catalog, *, producer=True, funded=True):
    stock = (100, 100, 100, 100) if funded else (0, 0, 0, 0)
    w = World(Grid.plain(42, 24), [Slot(i, age=2, stock=stock) for i in (1, 2)], hz=2,
              rules=catalog.rules)
    starts = {1: (5, 10), 2: (36, 10)}
    for i, pos in starts.items():
        w.spawn(i, "town_center", pos)
        if producer:
            w.spawn(i, "barracks", (10.5 if i == 1 else 30.5, 7.5))
    return w, starts


def policy(w, starts, c, owner, civ, token=TOKEN, **kw):
    seat = Seat(owner, w.grid.rows, starts, civ=civ)
    probe = script(f"""
        (defrule (true) => (up-get-fact unit-type-count {token} 1))
        (defrule (unit-available {token}) => (set-goal 2 1))
        (defrule (can-afford-unit {token}) => (set-goal 3 1))
        (defrule (unit-type-count-total {token} == 0)
                 (can-train {token}) => (train {token}))
    """)
    return HostController(probe, seat, catalog=c, **kw)


class UniqueLineTests(TestCase):
    def test_one_shared_catalog_two_seats_and_reversed_bindings(self):
        c = registry()
        before = dict(c.constants)
        for reverse in (False, True):
            w, starts = setup(c)
            a = ("britons", "militia", -296)
            b = ("byzantines", "spearman", -295)
            views = {i: w.observe(i) for i in starts}
            orders = {}
            for owner, (civ, expected, line) in enumerate((b, a) if reverse else (a, b), 1):
                outputs = []
                for fast in (False, True):
                    for token in (TOKEN, str(line)):
                        host = policy(w, starts, c, owner, civ, token, batch_misses=fast)
                        orders[owner] = host(views[owner])
                        self.assertEqual(host.goals, {1: 0, 2: 1, 3: 1})
                        self.assertEqual([(q.verb, q.item) for q in orders[owner]], [("train", expected)])
                        self.assertFalse(host.approximation_counts)
                        outputs.append(orders[owner])
                self.assertTrue(all(x == outputs[0] for x in outputs))
            receipts = w.issue(orders)
            self.assertEqual([r[2] for r in receipts], ["", ""])
            for k in starts:
                price = c.rules.types[orders[k][0].item].cost
                self.assertEqual(w.observe(k).stock, tuple(100 - n for n in price))
            for _ in range(70):
                w.step()
            for k, civ in enumerate(("byzantines", "britons") if reverse else ("britons", "byzantines"), 1):
                host = policy(w, starts, c, k, civ)
                self.assertEqual(host(w.observe(k)), ())
                self.assertEqual(host.goals[1], 1)
            self.assertEqual(before, c.constants)
            audit(w)

    def test_binding_does_not_create_resources_or_a_producer(self):
        c = registry()
        for producer, funded in ((False, True), (True, False)):
            w, starts = setup(c, producer=producer, funded=funded)
            p = policy(w, starts, c, 1, "britons")
            view = w.observe(1)
            self.assertFalse(p(view))
            self.assertEqual(p.goals.get(3, 0), int(funded))
            self.assertFalse(p.approximation_counts)
            self.assertEqual(w.observe(1).stock, view.stock)

    def test_unregistered_or_mismatched_rank_never_grants_a_unit(self):
        c = registry()
        c.unique["briton"][TOKEN] = -295
        w, starts = setup(c)
        for civ in ("unknown", "example", "britons"):
            with self.assertRaises(ScriptError):
                policy(w, starts, c, 1, civ)(w.observe(1))
            p = policy(w, starts, c, 1, civ, allow_approximate=True)
            self.assertFalse(p(w.observe(1)))
            self.assertIn("unavailable:line:" + TOKEN, p.approximation_counts)
        self.assertNotIn(TOKEN, c.constants)

    def test_explicit_binding_still_wins(self):
        c = registry()
        w, starts = setup(c)
        p = policy(w, starts, c, 1, "britons", constants={TOKEN: -295})
        self.assertEqual([o.item for o in p(w.observe(1))], ["spearman"])
        default = policy(w, starts, c, 1, "britons")
        self.assertEqual([o.item for o in default(w.observe(1))], ["militia"])

    def test_restored_seats_keep_their_own_line(self):
        c = registry()
        probe = local("""
          (defrule (unit-type-count my-unique-unit-line == 0)
                   => (set-goal 31 my-unique-unit-line))
        """)
        cfg = Match(spacing=35, limit_s=80)
        pkg = {1: replace(probe, civ="britons"), 2: replace(probe, civ="byzantines")}
        first = ScriptMatch(cfg, pkg, catalog=c)
        first.run(6)
        restored = host_snapshot.loads(ScriptMatch(cfg, pkg, catalog=c), host_snapshot.dumps(first))
        for game in (first, restored):
            game.run(10)
            for owner, expected in ((1, -296), (2, -295)):
                goal, = game.scan_summary(owner, goals=(31,))["goals"].values()
                self.assertEqual(goal, expected)
        self.assertEqual(host_snapshot.dumps(first), host_snapshot.dumps(restored))

    @skipUnless(os.environ.get("AOE2_TEST_PROFILES"), "requires a local Build 188329 conversion")
    def test_registered_line_pays_and_completes_at_both_ranks(self):
        pair = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        c, _ = converted.script_catalog(pair)
        self.assertEqual(c.unique["briton"][TOKEN], -276)
        self.assertEqual(c.lines[-276], (8, 530))
        probe = script("""
            (defrule (unit-available my-unique-unit-line)
                     (can-afford-unit my-unique-unit-line)
                     (can-train my-unique-unit-line)
                     => (train my-unique-unit-line))
        """)
        starts = {1: (8, 14), 2: (32, 14)}
        for techs, rank in (((), 8), ((c.techs[360],), 530)):
            with self.subTest(rank=rank):
                price = (0, 35, 40, 0)
                slots = [Slot(1, age=4, civ="britons", stock=price, techs=techs),
                         Slot(2, age=4, civ="britons")]
                w = World(Grid.plain(40, 32), slots, rules=pair.rules, systems=pair.options["systems"], hz=2)
                for k, pos in starts.items():
                    w.spawn(k, pair.options["base"], pos)
                producer = w.spawn(1, "castle", (14, 6))
                seat = Seat(1, w.grid.rows, starts, civ="britons")
                ai = HostController(probe, seat, catalog=c, rules=pair.rules, book=pair.options)
                order, = ai(w.observe(1))
                self.assertFalse(ai.approximation_counts)
                self.assertEqual((order.actor, order.verb, order.item), (producer, "train", c.objects[rank]))
                receipt, = w.issue({1: [order]})
                self.assertEqual(receipt[2], "")
                self.assertEqual(receipt.serial, (1, 0))
                self.assertEqual(w.observe(1).stock, (0, 0, 0, 0))
                self.assertEqual(tuple(w.players[1].totals["spent"]), price)
                for _ in range(36):
                    w.step()
                trained, = [e for e in w.events if e["event"] == "trained"]
                self.assertEqual((trained["tick"], trained["actor"], trained["kind_name"]),
                                 (36, producer, c.objects[rank]))
                self.assertIn(trained["target"], {u.id for u in w.observe(1).own})
                audit(w)
