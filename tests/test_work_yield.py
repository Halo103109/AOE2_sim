"""Optional integer yield ratios: site stock consumed versus cargo carried.

Every rule here is a public synthetic one. No real civilization number is applied.
"""
from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
import json
from pathlib import Path
import random
import unittest

from sim import Grid, Order, Rules, Slot, World, accounting
from sim.economy import audit
from sim.harvest import Harvest, default_config
from sim.rules import digest

REFERENCE = Path(__file__).resolve().parents[1] / "reference.json"
# Digests of the unconfigured scenario in ``_plain`` taken from the code before yield ratios.
PLAIN = {
    1: ("b6c0a9d6ad82b6db3d54ce0024b5c5f5c4a951ed53a4ec69c1b7d30c5394662f",
        "ffbf488b323e721f63b2700627fbf9a76f0920c0960e746b207fc79c1d4136f0",
        "5e8053e37685d583f1b9d8e3e8acd4cf48c895de2e2616d67adf6bca82ceaa22"),
    4: ("96b36f015e36b64f3f493e27eb645730344b242d3aef2949aeda960ada778769",
        "b89b95a159f4a068381946191cef51767f03fcaccd878a0b90e9c8cc0e10ee90",
        "0f39e20fca12229f4ea2f05d719d1b47dc573695422a7f275d6467716a1ef875"),
}
DEFAULT_FINGERPRINT = "c78f8a06cb67db8d8afea4ff078eb3eb187811211b91eae84da63bf3ebced87f"


def ratio(consumed, carried, labor="carried"):
    return {"consumed": consumed, "carried": carried, "labor": labor}


def rules(carry=10, rate=1.0, farm=6):
    doc = json.loads(REFERENCE.read_text(encoding="utf8"))
    doc["types"]["villager"]["capacity"] = carry
    doc["rates"]["food"] = rate
    doc["supplies"]["farm"] = ["food", farm]
    return Rules.from_dict(doc)


def world(yields=None, *, hz=4, source="berry", slots=(1,), stock=(0, 0, 0, 0), extra=None, **kw):
    cfg = default_config()
    cfg["farm_sources"] = {"farm": "farm"}
    if yields is not None:
        cfg["sources"][source]["yield_ratios"] = yields
    for name, patch in (extra or {}).items():
        cfg["sources"][name].update(patch)
    return World(Grid.plain(24, 16), [Slot(s, team=1, stock=stock) for s in slots], rules=rules(**kw),
                 hz=hz, trace=True, systems={"harvest": cfg}, limit_s=900)


def site(w, owner=1, amount=12, source="berry", workers=((8.5, 8.0),), pos=(9.3, 8.0)):
    w.spawn(owner, "town_center", (6, 8))
    ids = [w.spawn(owner, "villager", p) for p in workers]
    return w.resource("food", pos, amount, source=source), ids


def gather(w, node, *units):
    by_owner = {}
    for u in units:
        owner = w.units[u].owner
        by_owner.setdefault(owner, []).append(Order(u, "gather", w.resource_handle(owner, node)))
    for row in w.issue(by_owner):
        if row[-1]:
            raise AssertionError(row)


def ledger(w, node):
    return w.harvest.state()["nodes"][str(node)]["yield"]


def check(w):
    audit(w)
    if not accounting.summarize(w)["reconciliation"]["ok"]:
        raise AssertionError("resource ledger does not reconcile")


def run(w, seconds):
    for _ in range(round(seconds * w.hz)):
        w.step()
        audit(w)
    check(w)


def carried(w, node):
    return sum(n for row in ledger(w, node)["carried"].values() for n in row.values())


class ConfigTests(unittest.TestCase):
    def test_absent_or_empty_ratios_keep_config_and_fingerprint(self):
        self.assertEqual(Harvest(default_config()).fingerprint, DEFAULT_FINGERPRINT)
        cfg = default_config()
        cfg["sources"]["berry"]["yield_ratios"] = {}
        self.assertEqual(Harvest(cfg).fingerprint, DEFAULT_FINGERPRINT)
        self.assertNotIn("yield_ratios", Harvest(cfg).export()["sources"]["berry"])
        cfg["sources"]["berry"]["yield_ratios"] = {"villager": ratio(2, 3, "consumed")}
        h = Harvest(cfg)
        self.assertNotEqual(h.fingerprint, DEFAULT_FINGERPRINT)
        self.assertEqual(h.export()["sources"]["berry"]["yield_ratios"], {"villager": ratio(2, 3, "consumed")})
        self.assertEqual(Harvest(json.loads(json.dumps(h.export()))).fingerprint, h.fingerprint)
        self.assertEqual(h.sources["berry"].ratio_for("trade_cart").cost, 1)

    def test_strict_validation(self):
        bad = [
            {"villager": ratio(0, 1)}, {"villager": ratio(1, 1001)}, {"villager": ratio(True, 2)},
            {"villager": ratio(1.0, 2)}, {"villager": ratio(1, 2, "both")},
            {"villager": {"consumed": 1, "carried": 2}},
            {"villager": {**ratio(1, 2), "bonus": 1}}, {"fishing_ship": ratio(1, 2)},
            {"villager": None}, [], {"": ratio(1, 2)},
        ]
        for value in bad:
            cfg = default_config()
            cfg["sources"]["berry"]["yield_ratios"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                Harvest(cfg)
        cfg = default_config()
        cfg["sources"]["farm"]["growth"] = {"rate": 1, "capacity": 5}
        cfg["sources"]["farm"]["yield_ratios"] = {"villager": ratio(1, 2)}
        with self.assertRaises(ValueError):
            Harvest(cfg)


class UnconfiguredTests(unittest.TestCase):
    @staticmethod
    def _plain(hz):
        cfg = default_config()
        cfg["farm_sources"] = {"farm": "farm"}
        w = World(Grid.plain(24, 16), [Slot(2, team=1, stock=(0, 200, 0, 0)), Slot(5, team=2)], hz=hz,
                  trace=True, systems={"harvest": cfg}, limit_s=600)
        w.spawn(2, "town_center", (6, 8))
        w.spawn(5, "town_center", (18, 8))
        a, b = w.spawn(2, "villager", (8.5, 8.0)), w.spawn(2, "villager", (8.5, 9.0))
        c = w.spawn(5, "villager", (15.5, 8.0))
        berry = w.resource("food", (9.3, 8.0), 25, source="berry")
        deer = w.resource("food", (9.3, 9.0), 30, source="hunt")
        tree = w.resource("wood", (14.7, 8.0), 20)
        w.step()
        w.issue({2: [Order(a, "gather", w.resource_handle(2, berry)),
                     Order(b, "gather", w.resource_handle(2, deer))],
                 5: [Order(c, "gather", w.resource_handle(5, tree))]})
        for _ in range(60 * hz):
            w.step()
        audit(w)
        return w

    def test_old_checksum_state_and_summary_are_byte_identical(self):
        for hz in (1, 4):
            with self.subTest(hz=hz):
                w = self._plain(hz)
                self.assertGreater(w.players[2].stock[0], 0)
                self.assertGreater(w.players[5].stock[1], 0)
                found = (w.checksum(), digest(w.harvest.state()), digest(accounting.summarize(w)))
                self.assertEqual(found, PLAIN[hz])
                self.assertFalse(any("yield" in row for row in w.harvest.state()["nodes"].values()))


class LaborBasisTests(unittest.TestCase):
    def timeline(self, yields, hz=4, seconds=6, amount=40):
        w = world(yields, hz=hz, carry=40)
        node, (v,) = site(w, amount=amount)
        gather(w, node, v)
        rows = []
        for _ in range(seconds):
            run(w, 1)
            u = w.units[v]
            rows.append((w.nodes[node].amount, u.cargo, u.cargo + Fraction(u.work, w.hz * 1_000_000)))
        return w, node, rows

    def test_carried_labor_keeps_income_and_stretches_the_site(self):
        _, _, base = self.timeline(None)
        w, node, rows = self.timeline({"villager": ratio(1, 2, "carried")})
        self.assertEqual([r[1:] for r in rows], [r[1:] for r in base])
        for left, cargo, _ in rows:
            self.assertEqual(left, 40 - cargo // 2)
        y = ledger(w, node)
        self.assertEqual(Fraction(*y["owed"]), Fraction(rows[-1][1] % 2, 2))

    def test_consumed_labor_keeps_depletion_and_scales_income(self):
        _, _, base = self.timeline(None)
        _, _, rows = self.timeline({"villager": ratio(1, 2, "consumed")})
        # The same labor removes the same site stock; cargo is twice the exact work done.
        self.assertEqual([r[0] for r in rows], [r[0] for r in base])
        self.assertEqual([r[1] for r in rows], [int(2 * r[2]) for r in base])
        self.assertGreater(base[-1][1], 0)
        # A lossy ratio on the same clock: three site units per carried unit.
        _, _, lossy = self.timeline({"villager": ratio(3, 1, "consumed")})
        self.assertEqual([r[1] for r in lossy], [int(r[2] / 3) for r in base])

    def test_full_runs_match_at_one_and_four_hz(self):
        for spec in (ratio(1, 2), ratio(1, 2, "consumed"), ratio(3, 4), ratio(4, 3, "consumed"), ratio(3, 1)):
            results = []
            for hz in (1, 4):
                w = world({"villager": spec}, hz=hz)
                node, (v,) = site(w, amount=13)
                gather(w, node, v)
                early = []
                for _ in range(5):
                    run(w, 1)
                    early.append((w.nodes[node].amount, w.units[v].cargo))
                run(w, 120)
                results.append((early, w.players[1].stock[0], ledger(w, node), w.nodes[node].amount))
            with self.subTest(spec=spec):
                self.assertEqual(results[0], results[1])
                self.assertEqual(results[0][3], 0)


class BoundaryTests(unittest.TestCase):
    def test_adjacent_workers_split_the_last_unit_without_minting(self):
        for order in ((0, 1), (1, 0)):
            w = world({"villager": ratio(1, 4)}, hz=1, carry=3, rate=5)
            node, ids = site(w, amount=1, workers=((8.5, 7.6), (8.5, 8.4)))
            gather(w, node, *(ids[i] for i in order))
            while w.nodes[node].amount:
                w.step()
                audit(w)
            with self.subTest(order=order):
                # Both stand at the site in the same tick; the first in unit order fills up.
                self.assertEqual([w.units[i].cargo for i in ids], [3, 1])
                self.assertEqual(w.nodes[node].amount, 0)
                self.assertEqual(carried(w, node), 4)
                y = ledger(w, node)
                self.assertEqual((y["owed"], y["settled"], y["written_off"]), ([0, 1], 0, [0, 1]))
        # 3:4 leaves a quarter unit nobody can turn into cargo: written off, never paid.
        w = world({"villager": ratio(3, 4)}, hz=1, carry=3, rate=5)
        node, ids = site(w, amount=1, workers=((8.5, 7.6), (8.5, 8.4)))
        gather(w, node, *ids)
        run(w, 3)
        y = ledger(w, node)
        self.assertEqual((carried(w, node), w.nodes[node].amount), (1, 0))
        self.assertEqual((y["settled"], y["written_off"], y["owed"]), (1, [1, 4], [0, 1]))
        offs = [e for e in w.events if e["event"] == "harvest_yield_written_off"]
        self.assertEqual([(e["cause"], e["amount"], e["residue"]) for e in offs], [("stranded", 1, [1, 4])])

    def test_lossy_remainder_is_written_off_once_and_work_stays_bounded(self):
        w = world({"villager": ratio(3, 1)}, hz=4)
        node, (v,) = site(w, amount=10)
        gather(w, node, v)
        run(w, 60)
        y = ledger(w, node)
        self.assertEqual((w.players[1].stock[0], carried(w, node), y["settled"], y["written_off"]), (3, 3, 1, [1, 1]))
        self.assertEqual(w.counts["harvest_yield_written_off"], 1)
        self.assertEqual(w.units[v].order.verb, "idle")
        # Work stops once the site is written off: at most one unit plus one tick stays banked.
        work = w.units[v].work
        self.assertLess(work, 2 * w.hz * 1_000_000)
        run(w, 30)
        self.assertEqual(w.units[v].work, work)

    def test_carry_space_limits_each_load(self):
        w = world({"villager": ratio(1, 4)}, hz=4, carry=3, rate=2)
        node, (v,) = site(w, amount=2)
        gather(w, node, v)
        peak = 0
        for _ in range(40 * 4):
            w.step()
            audit(w)
            peak = max(peak, w.units[v].cargo)
        check(w)
        self.assertEqual((peak, w.players[1].stock[0], w.nodes[node].amount), (3, 8, 0))
        # A source carry limit below the worker's base limit applies to yield nodes too.
        w = world({"villager": ratio(1, 4)}, hz=4, carry=10, rate=2,
                  extra={"berry": {"gatherer_capacities": {"villager": 2}}})
        node, (v,) = site(w, amount=2)
        gather(w, node, v)
        peak = 0
        for _ in range(40 * 4):
            w.step()
            peak = max(peak, w.units[v].cargo)
        check(w)
        self.assertEqual((peak, w.players[1].stock[0]), (2, 8))

    def test_switch_death_and_destruction_keep_both_ledgers(self):
        w = world({"villager": ratio(2, 3)}, hz=4, carry=10)
        node, (a, b) = site(w, amount=9, workers=((8.5, 7.6), (8.5, 8.4)))
        other = w.resource("food", (9.3, 9.2), 30)
        gather(w, node, a, b)
        run(w, 2.5)
        # Switching keeps the integer cargo but drops unfinished work on the old site.
        before = w.units[a].cargo
        gather(w, other, a)
        self.assertEqual((w.units[a].cargo, w.units[a].work), (before, 0))
        lost = w.units[b].cargo
        self.assertGreater(lost, 0)
        w.kill(w.units[b], 0)
        run(w, 60)
        self.assertEqual(w.players[1].totals["lost"][0], lost)
        self.assertEqual(w.nodes[node].amount, 9 - w.harvest.state()["nodes"][str(node)]["collected"]
                         - ledger(w, node)["settled"])
        # A field destroyed while it owes part of a unit settles that unit, never resells it.
        w = world({"villager": ratio(2, 3)}, source="farm", hz=4, stock=(0, 200, 0, 0), farm=6)
        w.spawn(1, "town_center", (6, 8))
        f = w.spawn(1, "farm", (10, 8))
        v = w.spawn(1, "villager", (8.5, 8.5))
        node = w.units[f].resource_id
        gather(w, node, v)
        while Fraction(*ledger(w, node)["owed"]) == 0 or w.nodes[node].amount == 6:
            w.step()
        owed = Fraction(*ledger(w, node)["owed"])
        left = w.nodes[node].amount
        w.kill(w.units[f], 0)
        run(w, 5)
        row = w.harvest.state()["nodes"][str(node)]
        self.assertEqual((row["destroyed"], row["yield"]["settled"]), (left - 1, 1))
        self.assertEqual(Fraction(*row["yield"]["written_off"]), 1 - owed)

    def test_decay_reaching_the_owed_unit_settles_it(self):
        extra = {"hunt": {"prep_seconds": 0, "decay_start": "on_register", "decay_rate": 0.5}}
        w = world({"villager": ratio(2, 3)}, source="hunt", hz=4, carry=1, extra=extra)
        node, (v,) = site(w, amount=3, source="hunt")
        other = w.resource("food", (9.3, 9.2), 30)
        gather(w, node, v)
        while Fraction(*ledger(w, node)["owed"]) == 0:
            w.step()
        gather(w, other, v)
        run(w, 20)
        y = ledger(w, node)
        self.assertEqual(w.nodes[node].amount, 0)
        offs = [e for e in w.events if e["event"] == "harvest_yield_written_off"]
        self.assertEqual([e["cause"] for e in offs], ["decay"])
        self.assertEqual(y["settled"], 1)
        depleted = [e for e in w.events if e["event"] == "harvest_depleted"]
        self.assertEqual([e["cause"] for e in depleted], ["decay"])

    def test_direct_hooks_refuse_double_counting(self):
        w = world({"villager": ratio(1, 2)})
        node, (v,) = site(w)
        plain = w.resource("food", (9.3, 9.2), 5, source="farm")
        with self.assertRaises(ValueError):
            w.harvest.on_collect(w, w.units[v], w.nodes[node], 1)
        with self.assertRaises(ValueError):
            w.harvest.draw(w, w.units[v], w.nodes[plain], 1)
        self.assertEqual(w.harvest.draw(w, w.units[v], w.nodes[node], 0), 0)


class PersistenceTests(unittest.TestCase):
    def test_reseeding_accumulates_and_state_round_trips(self):
        w = world({"villager": ratio(1, 2)}, source="farm", hz=4, stock=(0, 200, 0, 0), farm=5, rate=2)
        w.spawn(1, "town_center", (6, 8))
        w.spawn(1, "mill", (13, 8))
        f = w.spawn(1, "farm", (10, 8))
        v = w.spawn(1, "villager", (8.5, 8.5))
        node = w.units[f].resource_id
        gather(w, node, v)
        run(w, 30)
        self.assertEqual((w.nodes[node].amount, w.players[1].stock[0]), (0, 10))
        self.assertEqual(w.issue({1: [Order(v, "renew", f)]})[0][-1], "")
        run(w, w.rules.types["farm"].seconds + 2)
        while Fraction(*ledger(w, node)["owed"]) == 0:
            w.step()
        h = w.harvest
        snap = json.loads(json.dumps(h.state()))
        copy = Harvest.from_state(h.export(), snap)
        self.assertEqual(copy.checksum(), h.checksum())
        clone = w.fork()
        run(w, 30)
        run(clone, 30)
        self.assertEqual(w.checksum(), clone.checksum())
        self.assertEqual((w.players[1].stock[0], carried(w, node)), (20, 20))
        row = h.state()["nodes"][str(node)]
        self.assertEqual((row["renewed"], row["collected"]), (5, 10))
        for path, value in ((("carried", "1", "villager"), 99), (("owed",), [1, 1]), (("owed",), [3, 2]),
                            (("settled",), -1), (("carried", "0"), {"villager": 1}), (("written_off",), [1, 3])):
            bad = deepcopy(snap)
            target = bad["nodes"][str(node)]["yield"]
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path=path, value=value), self.assertRaises(ValueError):
                h.load_state(bad)
        bad = deepcopy(snap)
        del bad["nodes"][str(node)]["yield"]
        with self.assertRaises(ValueError):
            h.load_state(bad)
        self.assertEqual(w.checksum(), clone.checksum())

    def test_session_reload_continues_with_owed_fraction(self):
        from sim.session import Session

        cfg = default_config()
        cfg["sources"]["berry"]["yield_ratios"] = {"villager": ratio(3, 4)}
        scene = dict(schema="sim.scenario.v1", map={"width": 24, "height": 16}, hz=4,
                     slots=[dict(id=3, team=1), dict(id=6, team=2)], systems={"harvest": cfg},
                     units=[dict(label="tc", owner=3, kind="town_center", pos=[6, 8]),
                            dict(label="v", owner=3, kind="villager", pos=[8.5, 8.0]),
                            dict(label="tc2", owner=6, kind="town_center", pos=[18, 8])],
                     nodes=[dict(label="b", kind="food", pos=[9.3, 8.0], amount=20, source="berry")],
                     orders=[dict(owner=3, actor="v", verb="gather", target="b")])
        game = Session.scenario(scene, manual=(3, 6))
        while True:
            game.step({3: [], 6: []})
            node = next(iter(game._world.harvest.state()["nodes"].values()))
            if node["yield"]["owed"] != [0, 1]:
                break
        saved = Session.loads(game.dumps(), expected=game.checksum)
        for _ in range(200):
            game.step({3: [], 6: []})
            saved.step({3: [], 6: []})
        self.assertEqual(game.checksum, saved.checksum)
        self.assertEqual(game.dumps(), saved.dumps())
        check(saved._world)


class SeatAndFuzzTests(unittest.TestCase):
    def test_non_contiguous_seats_get_separate_credit(self):
        w = world({"villager": ratio(1, 3)}, slots=(2, 5), hz=4, carry=4)
        w.spawn(2, "town_center", (6, 8))
        w.spawn(5, "town_center", (13, 8))
        a = w.spawn(2, "villager", (8.5, 8.0))
        b = w.spawn(5, "villager", (10.5, 8.0))
        node = w.resource("food", (9.5, 8.0), 7, source="berry")
        w.step()
        gather(w, node, a, b)
        run(w, 60)
        y = ledger(w, node)
        self.assertEqual(set(y["carried"]), {"2", "5"})
        for seat in (2, 5):
            got = y["carried"][str(seat)]["villager"]
            self.assertEqual(w.players[seat].totals["collected"][0], got)
            self.assertEqual(w.players[seat].stock[0], got)
        self.assertEqual(carried(w, node), 21)

    def test_seeded_mixed_ratios_never_mint(self):
        for seed in range(8):
            rng = random.Random(seed)
            hz = rng.choice((1, 4))
            spec = ratio(rng.randint(1, 5), rng.randint(1, 5), rng.choice(("carried", "consumed")))
            extra = {"berry": {"decay_start": "on_harvest", "decay_rate": rng.choice((0.25, 1.0))}} \
                if rng.random() < .5 else None
            w = world({"villager": spec}, hz=hz, carry=rng.randint(1, 6), rate=rng.choice((.5, 1, 3)), extra=extra)
            supply = rng.randint(1, 25)
            node, ids = site(w, amount=supply, workers=((8.5, 7.6), (8.5, 8.4), (8.5, 9.2))[:rng.randint(1, 3)])
            gather(w, node, *ids)
            for _ in range(90 * hz):
                w.step()
                audit(w)
                y = ledger(w, node)
                self.assertLess(Fraction(*y["owed"]), 1)
            check(w)
            y = ledger(w, node)
            row = w.harvest.state()["nodes"][str(node)]
            total = carried(w, node)
            with self.subTest(seed=seed, spec=spec):
                self.assertEqual(w.nodes[node].amount, 0)
                self.assertLessEqual(total * Fraction(spec["consumed"], spec["carried"]), row["collected"] + y["settled"])
                self.assertEqual(row["collected"] + y["settled"] + row["decayed"], supply)
                self.assertEqual(w.players[1].totals["collected"][0], total)
                self.assertEqual(w.players[1].stock[0], total)
                if not extra:
                    self.assertEqual(total, supply * spec["carried"] // spec["consumed"])


if __name__ == "__main__":
    unittest.main()
