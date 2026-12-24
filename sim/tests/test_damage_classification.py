"""Direct and splash damage come from the resolved hit, not from nominal arrival ticks."""
from collections import Counter
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize as account
from sim.raid_report import summarize as raid


def missiles(kind, mode="line", **weapon):
    return {"projectiles": {"weapons": {kind: {"mode": mode, **weapon}}, "default": None}}


def area(kind):
    return {**missiles(kind), "battlefield": {"weapons": {kind: {"radius": 1.5, "falloff": "flat"}}}}


def fight(systems, target, others, *, shooter="archer", at=(5.5, 8.5), shots=1, hz=4, ticks=12):
    """One seat-1 shooter attacks ``target``. Rows are ``(kind, position[, hp])``."""
    raw = Rules.load().export()
    raw["types"][shooter].update(accuracy=1, shots=shots)
    w = World(Grid.plain(24, 16), [Slot(1, age=3), Slot(2, age=3)], hz=hz, trace=True,
              rules=Rules.from_dict(raw), systems=systems)
    source = w.spawn(1, shooter, at)
    ids = [w.spawn(2, kind, pos, hp=hp[0] if hp else None) for kind, pos, *hp in (target, *others)]
    w.initial_hp = {uid: u.hp for uid, u in w.units.items()}
    w.observe(1)
    receipt, = w.issue({1: (Order(source, "attack", w.contact_id(1, ids[0])),)})
    assert not receipt[-1], receipt
    for _ in range(ticks):
        w.step()
    return w, ids


def hits(w, kind="damage"):
    return [e for e in w.events if e["event"] == kind]


def legacy(w):
    """The same finished game as an older engine logged it, without the splash field."""
    old = deepcopy(w)
    for e in hits(old):
        del e["splash"]
    return old


class DamageClassificationTests(TestCase):
    def check(self, w, *, direct, splash, overkill=0, kills=0):
        """Both reports agree with each other, the event log and every victim's health."""
        rows = hits(w)
        self.assertTrue(all(type(e["splash"]) is bool for e in rows))
        book, view = account(w), raid(w)
        self.assertTrue(book["reconciliation"]["ok"], book["reconciliation"]["errors"])
        combat = book["players"]["1"]["combat"]
        dealt, enemy = combat["damage_dealt"], view["players"]["1"]["raid_damage_dealt"]["enemy"]
        self.assertEqual(dealt["total"]["actual"], direct + splash)
        self.assertEqual(dealt["splash"]["actual"], splash)
        self.assertEqual(enemy["direct"]["actual"], direct)
        self.assertEqual(enemy["splash"], dealt["splash"])
        self.assertEqual(enemy["total"], dealt["total"])
        taken = view["players"]["2"]["raid_damage_taken"]["from_enemy"]
        self.assertEqual((taken["direct"], taken["splash"]), (enemy["direct"], enemy["splash"]))
        self.assertEqual(dealt["total"]["overkill"], overkill)
        self.assertEqual(combat["kills"]["total"], kills)
        self.assertEqual(sum(enemy["kills_by_category"].values()), kills)
        self.assertEqual(len(hits(w, "death")), kills)
        lost = Counter()
        for e in rows:
            lost[e["target"]] += e["damage"]
        for uid, hp in w.initial_hp.items():
            left = w.units[uid].hp if uid in w.units else 0
            self.assertAlmostEqual(hp - lost[uid], left, msg=f"unit {uid}")
        return book, view

    def test_early_contact_still_reports_real_splash(self):
        w, (ram, knight) = fight(area("archer"), ("ram", (8, 8.5)), [("knight", (8, 9.6))], hz=10, ticks=30)
        fired = hits(w, "fire")[0]
        first = hits(w)[0]
        self.assertLess(first["tick"], fired["impact"], "case must land before the nominal tick")
        self.assertEqual([(e["target"], e["splash"]) for e in hits(w)],
                         [(ram, False), (knight, True)] * 2)
        proposed = sum(d for e in hits(w, "impact") for _, d in e["splash"])
        self.assertEqual(proposed, 4)
        self.check(w, direct=2, splash=4)

    def test_interception_and_piercing_are_direct(self):
        cases = {
            "interception": (missiles("archer"), ("knight", (9, 8.5)), [("knight", (8, 8.5))]),
            "piercing": (missiles("archer", "pierce", extension=3),
                         ("knight", (7.5, 8.5)), [("knight", (9.5, 8.5))]),
        }
        for name, (systems, target, others) in cases.items():
            with self.subTest(name):
                w, (_, other) = fight(systems, target, others, ticks=6)
                struck = [e for e in hits(w) if e["target"] == other]
                self.assertEqual([(e["damage"], e["splash"]) for e in struck], [(2, False)])
                self.assertEqual(struck[0]["tick"], hits(w, "fire")[0]["impact"],
                                 "a bystander on the nominal tick used to look like splash")
                self.check(w, direct=sum(e["damage"] for e in hits(w)), splash=0)

    def test_simultaneous_lethal_splash_counts_actual_loss_and_one_kill(self):
        w, (ram, knight) = fight(area("archer"), ("ram", (8, 8.5)), [("knight", (8, 9.6), 1)],
                                 shots=2, hz=10, ticks=10)
        rows = [e for e in hits(w) if e["target"] == knight]
        self.assertEqual([(e["damage"], e["overkill"], e["splash"]) for e in rows],
                         [(1, 1, True), (0, 2, True)])
        self.assertEqual(len({e["tick"] for e in rows}), 1)
        book, _ = self.check(w, direct=2, splash=1, overkill=3, kills=1)
        # The proposal at impact is 4, which must never be booked as lost health.
        self.assertEqual(book["players"]["1"]["combat"]["damage_dealt"]["splash"],
                         {"hits": 2, "actual": 1, "overkill": 3, "raw": 4})

    def test_tower_without_area_weapon_is_direct_building_fire(self):
        w, (_, front) = fight(missiles("tower"), ("knight", (10, 8)), [("knight", (9.4, 8))],
                              shooter="tower", at=(5, 8), ticks=16)
        amount = 6
        self.assertEqual([e["damage"] for e in hits(w)], [3, 3])
        self.assertEqual({e["target"] for e in hits(w)}, {front})
        _, view = self.check(w, direct=amount, splash=0)
        fire = view["players"]["1"]["building_fire_dealt"]["damage"]
        self.assertEqual((fire["direct"]["actual"], fire["splash"]["actual"]), (amount, 0))

    def test_historical_resolution_marks_splash_too(self):
        systems = {"battlefield": area("archer")["battlefield"]}
        w, (ram, knight) = fight(systems, ("ram", (8, 8.5)), [("knight", (8, 9.6))], hz=10, ticks=12)
        self.assertEqual([(e["target"], e["splash"]) for e in hits(w)], [(ram, False), (knight, True)])
        self.check(w, direct=1, splash=hits(w)[1]["damage"])

    def test_default_engine_log_is_unchanged_and_still_reported_as_direct(self):
        inert = ({"timing": {}}, {"battlefield": {}}, {"projectiles": {"default": None}},
                 {"battlefield": {"elevation": {"high_multiplier": 1.25}}})
        for systems in (None, *inert):
            w, _ = fight(systems, ("ram", (8, 8.5)), [("knight", (8, 9.6))], shots=2, hz=10, ticks=30)
            rows = hits(w)
            self.assertGreater(len(rows), 2)
            self.assertFalse(any("splash" in e for e in rows))
            total = sum(e["damage"] for e in rows)
            self.assertEqual(account(w)["players"]["1"]["combat"]["damage_dealt"]["splash"]["hits"], 0)
            enemy = raid(w)["players"]["1"]["raid_damage_dealt"]["enemy"]
            self.assertEqual((enemy["direct"]["actual"], enemy["splash"]["hits"]), (total, 0))

    def test_events_without_the_field_keep_the_old_inference_and_same_totals(self):
        w, _ = fight(area("archer"), ("ram", (8, 8.5)), [("knight", (8, 9.6))], hz=10, ticks=30)
        old = legacy(w)
        new_book, old_book = account(w), account(old)
        self.assertTrue(old_book["reconciliation"]["ok"])
        dealt = [b["players"]["1"]["combat"]["damage_dealt"] for b in (new_book, old_book)]
        # A missing field is not reconstructed: the old report keeps its old (wrong) subset.
        self.assertEqual([d.pop("splash")["actual"] for d in dealt], [4, 0])
        self.assertEqual(*dealt)
        totals = [raid(x)["players"]["1"]["raid_damage_dealt"]["enemy"]["total"] for x in (w, old)]
        self.assertEqual(*totals)
