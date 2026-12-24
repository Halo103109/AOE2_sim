"""Targeted ram regression. Different fixture stats prove identity, not DAT fidelity."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from sim import Grid, Order, Rules, Slot, World
from sim.accounting import summarize as account
from sim.combat import damage
from sim.economy import audit
from sim.per import Seat
from sim.per.host_catalog import Catalog
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.raid_report import summarize
from sim.tests.test_host_vm import script


def index(types, ranks=None):
    return dict(schema="sim.catalog.index.v1", types={k: {"id": i} for k, i in types},
                techs={}, lines={} if ranks is None else
                {"-291": [dict(key=k, id=i) for k, i in ranks]})


def profile():
    raw = Rules.load().export()
    raw["types"]["ram"].update(age=2, seconds=2)
    raw["types"]["battering_ram"] = dict(raw["types"]["ram"], age=3, attack=19,
                                        bonus=[["building", 38]], cost=[0, 81, 23, 0])
    ranks = [("ram", 1258), ("battering_ram", 35)]
    return Catalog(Rules.from_dict(raw), index(reversed(ranks), ranks+ranks[-1:]))


def game(c, age=3, stock=(200, 500, 500, 200)):
    w = World(Grid.plain(36, 28), [Slot(1, age=age, stock=stock), Slot(2)],
              hz=2, trace=True, rules=c.rules)
    w.spawn(1, "town_center", (4, 4))
    w.spawn(2, "town_center", (31, 20))
    w.spawn(1, "workshop", (12.5, 12.5))
    return w


def controller(c, w, body, loose=False):
    return HostController(script(body), Seat(1, w.grid.rows, {1: (4, 4), 2: (31, 20)}),
                          catalog=c, allow_approximate=loose)


class RamTests(TestCase):
    def scan(self, ai, w):
        orders = ai(w.observe(1))
        receipts = w.issue({1: orders})
        self.assertTrue(all(r[-1] == "" for r in receipts), receipts)
        ai.acknowledge(w.tick, receipts)
        return orders

    def test_one_bound_rank_is_one_actor_and_cannot_buy_the_missing_rank(self):
        for code, c in ((35, Catalog()), (1258, Catalog(index=index([("ram", 1258)])))):
            other = 35 if code == 1258 else 1258
            self.assertEqual((c.constants["battering-ram"], c.constants["feudal-battering-ram"]), (35, 1258))
            self.assertEqual((c.ids["ram"], c.constants["ram"]), (code, code))
            self.assertEqual(c.object_ids(-291), (code,))
            self.assertFalse(c.object_ids(other))
            w = game(c)
            w.spawn(1, "ram", (8, 8))
            ai = controller(c, w, f"""(defrule (true) =>
                (up-get-fact unit-type-count {code} 1) (up-get-fact unit-type-count {other} 2)
                (up-get-fact unit-type-count battering-ram-line 3)
                (up-get-fact unit-type-count class-siege-weapon 4) (train {other}))""", loose=True)
            self.assertFalse(self.scan(ai, w))
            self.assertEqual(ai.goals, {1: 1, 2: 0, 3: 1, 4: 1})
            self.assertIn(f"unavailable:object:{other}", ai.state.approximations)

    def test_duplicate_native_rank_rejected_and_empty_explicit_line_respected(self):
        with self.assertRaisesRegex(ScriptError, "duplicate catalog object id 35"):
            Catalog(index=index([("scout", 35), ("ram", 35)]))
        self.assertFalse(Catalog(index=index([("ram", 1258)], [])).object_ids(-291))

    def test_both_ranks_and_one_pending_job(self):
        c = profile()
        self.assertEqual(c.object_ids(-291), (1258, 35))
        w = game(c)
        w.spawn(1, "ram", (6.5, 8.5))
        w.spawn(1, "battering_ram", (7.5, 8.5))
        ai = controller(c, w, """
          (defrule (true) => (train battering-ram) (disable-self))
          (defrule (true) =>
              (up-get-fact unit-type-count 1258 1) (up-get-fact unit-type-count 35 2)
              (up-get-fact unit-type-count battering-ram-line 3)
              (up-get-fact unit-type-count-total 1258 4) (up-get-fact unit-type-count-total 35 5)
              (up-get-fact unit-type-count-total battering-ram-line 6)
              (up-full-reset-search) (up-find-local c: battering-ram-line c: 5))""")
        self.assertEqual(len(self.scan(ai, w)), 1)
        w.step()
        self.assertFalse(self.scan(ai, w))
        self.assertEqual(tuple(ai.goals[i] for i in range(1, 7)), (1, 1, 2, 1, 2, 3))
        handles = ai.state.memory["lists"][1]
        self.assertEqual(len(handles), 2)
        self.assertEqual(len(set(handles)), 2)

    def test_price_age_and_gold_gates_are_independent(self):
        c = profile()
        for age, gold, allowed in ((2, 75, (1258,)), (3, 22, ()), (3, 23, (35,)), (3, 75, (1258, 35))):
            w = game(c, age, (0, 160, gold, 0))
            ai = controller(c, w, """
              (defrule (can-train feudal-battering-ram) => (set-goal 1 1258))
              (defrule (can-train battering-ram) => (set-goal 2 35))""")
            self.assertFalse(self.scan(ai, w))
            self.assertEqual(tuple(ai.goals.values()), allowed)
            self.assertEqual(w.observe(1).stock, (0, 160, gold, 0))

    def test_train_charge_once_and_attribute_first_building_hit_to_correct_rank(self):
        c = profile()
        for code, name, token, other in ((1258, "ram", "feudal-battering-ram", 35),
                                         (35, "battering_ram", "battering-ram", 1258)):
            with self.subTest(code=code):
                w = game(c)
                target = w.spawn(2, "house", (18, 12))
                spec = w.players[1].types[name]
                stock = w.observe(1).stock
                ai = controller(c, w, f"""
                  (defrule (can-train {token}) =>
                    (up-setup-cost-data 1 10) (up-add-object-cost c: {token} c: 1)
                    (up-get-object-type-data c: {token} 28 14) (train {token}) (disable-self))
                  (defrule (true) =>
                    (up-get-fact unit-type-count {code} 1) (up-get-fact unit-type-count {other} 2)
                    (up-get-fact unit-type-count-total {code} 3)
                    (up-get-fact unit-type-count-total battering-ram-line 4)
                    (up-get-fact unit-type-count class-siege-weapon 5))
                  (defrule (unit-type-count {code} == 1) =>
                    (set-strategic-number sn-focus-player-number 2) (up-full-reset-search)
                    (up-find-local c: battering-ram-line c: 8)
                    (up-set-target-object 1 c: 0) (up-get-object-data 1 6)
                    (up-find-remote c: house c: 1)
                    (up-target-objects 0 action-default -1 -1) (disable-self))""")
                order, = self.scan(ai, w)
                self.assertEqual((order.verb, order.item), ("train", name))
                f, wood, gold, stone = spec.cost
                self.assertEqual(tuple(ai.goals[i] for i in range(10, 15)), (f, wood, stone, gold, spec.attack))
                self.assertEqual(tuple(ai.goals[i] for i in range(1, 6)), (0, 0, 1, 1, 0))
                paid = tuple(v-n for v, n in zip(stock, spec.cost))
                self.assertEqual(w.observe(1).stock, paid)
                for _ in range(16):
                    w.step()
                    if any(u.kind == name for u in w.observe(1).own):
                        break
                actor, = [u for u in w.observe(1).own if u.kind == name]
                before = w.units[target].hp
                self.assertEqual(self.scan(ai, w), (Order(actor.id, "attack", w.contact_id(1, target)),))
                self.assertEqual(tuple(ai.goals[i] for i in range(1, 7)), (1, 0, 1, 1, 1, code))
                for _ in range(80):
                    w.step()
                    if w.units[target].hp != before:
                        break
                hit = before - w.units[target].hp
                self.assertEqual(hit, damage(spec, w.players[2].types["house"]))
                self.assertEqual(w.observe(1).stock, paid)
                report = summarize(w)["players"]["1"]["rams"]
                self.assertEqual([u["id"] for u in report["units"]], [actor.id])
                self.assertEqual(report["enemy_building_damage"]["actual"], hit)
                self.assertFalse(ai.state.approximations)
                audit(w)

    def test_upgrade_moves_live_and_queued_rank_but_refunds_the_price_paid_once(self):
        raw = profile().rules.export()
        raw["techs"]["castle_ram"] = dict(producer="range", age=3, seconds=1, cost=[0, 0, 0, 0],
                                          convert=["ram", "battering_ram"])
        raw["types"]["ram"]["seconds"] = raw["types"]["battering_ram"]["seconds"] = 20
        c = Catalog(Rules.from_dict(raw), index([("ram", 1258), ("battering_ram", 35)]))
        ids = {k: c.ids[k] for k in ("ram", "battering_ram")}
        self.assertEqual(ids, {"ram": 1258, "battering_ram": 35})
        w = game(c)
        lab, live = w.spawn(1, "range", (18.5, 12.5)), w.spawn(1, "ram", (6.5, 8.5))
        shop, = [u.id for u in w.units.values() if u.kind == "workshop"]
        w.observe(1)

        def ranks():
            own = [u for u in w.units.values() if u.owner == 1]
            return (Counter(ids[u.kind] for u in own if u.kind in ids),
                    Counter(ids[j.item] for u in own for j in u.queue if j.item in ids))

        def order(*orders):
            return [r[-1] for r in w.issue({1: orders})]

        stock = w.observe(1).stock
        self.assertEqual(order(Order(shop, "train", item="ram"), Order(lab, "research", item="castle_ram")), ["", ""])
        paid = tuple(a - b for a, b in zip(stock, w.observe(1).stock))
        self.assertEqual(paid, (0, 160, 75, 0))
        self.assertEqual(ranks(), ({1258: 1}, {1258: 1}))
        w.advance(until=2)
        self.assertEqual(w.units[live].kind, "battering_ram")
        self.assertEqual(ranks(), ({35: 1}, {35: 1}))
        self.assertEqual(order(Order(shop, "cancel")), [""])
        self.assertEqual(w.observe(1).stock, stock)
        self.assertEqual(order(Order(shop, "cancel")), ["empty"])
        self.assertEqual(w.observe(1).stock, stock)
        self.assertEqual(ranks(), ({35: 1}, {}))
        report = account(w)
        self.assertTrue(report["reconciliation"]["ok"], report["reconciliation"]["errors"])
        books = report["players"]["1"]["economy"]
        self.assertEqual([(books[k]["wood"], books[k]["gold"]) for k in ("spent", "refund")], [(160, 75)] * 2)
        self.assertEqual(books["cancellations"]["count"], 1)

    def test_strict_cli_per_xs_train_to_completion(self):
        # Shorten/relocate training just for a portable three-second CLI fixture.
        raw = Rules.load().export()
        raw["types"]["ram"].update(age=1, producer="town_center", seconds=1)
        payload = json.dumps(raw).encode()
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "rules.json").write_bytes(payload)
            info = index([("ram", 1258)])
            info["rules_sha256"] = sha256(payload).hexdigest()
            (d / "index.json").write_text(json.dumps(info), encoding="utf8")
            (d / "check.xs").write_text("void Ready() { xsSetGoal(1, 1); }", encoding="utf8")
            (d / "check.per").write_text("""
                (include "check")
                (defrule (true) => (xs-script-call "Ready") (disable-self))
                (defrule (goal 1 1) (unit-type-count-total battering-ram-line == 0)
                         (can-train feudal-battering-ram) => (train feudal-battering-ram))
                (defrule (unit-type-count feudal-battering-ram == 1)
                         (unit-type-count-total battering-ram-line == 1)
                         => (xs-script-call "Ready") (disable-self))""", encoding="utf8")
            result = subprocess.run([sys.executable, "-B", "-E", "-S", "-m", "sim.per.host",
                                     "probe", str(d), "check.per", "--rules", str(d / "rules.json"),
                                     "--catalog", str(d / "index.json"), "--seconds", "3"],
                                    capture_output=True, text=True, timeout=20,
                                    cwd=Path(__file__).resolve().parents[2])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report["ok"], report["xs_calls"], report["accepted"]), (True, 2, {"train/ram": 1}))
        self.assertEqual([e["item"] for e in report["completed"]], ["ram"])
        self.assertEqual((report["rejected"], report["approximations"]), ({}, []))
        self.assertEqual(tuple(a-b for a, b in zip(report["initial_stock"], report["final_stock"])), (0, 160, 75, 0))

    def test_line_resolves_for_this_seat_not_the_first_rank_or_cheapest_quote(self):
        raw = profile().rules.export()
        raw["civilizations"] = {"castle_only": {"disabled": ["ram"]}}
        c = Catalog(Rules.from_dict(raw), index([("ram", 1258), ("battering_ram", 35)]))
        w = World(Grid.plain(36, 28), [Slot(1, age=3, stock=(200, 500, 500, 200),
                                            civ="castle_only"), Slot(2)], hz=2, trace=True, rules=c.rules)
        w.spawn(1, "town_center", (4, 4))
        w.spawn(2, "town_center", (31, 20))
        w.spawn(1, "workshop", (12.5, 12.5))
        ai = controller(c, w, """
            (defrule (can-train 35) => (set-goal 1 1))
            (defrule (can-train battering-ram-line) => (set-goal 2 1))
            (defrule (true) => (up-setup-cost-data 1 10)
                (up-add-object-cost c: battering-ram-line c: 1)
                (train battering-ram-line) (disable-self))""")
        order, = self.scan(ai, w)
        self.assertEqual((order.verb, order.item), ("train", "battering_ram"))
        self.assertEqual((ai.goals[1], ai.goals[2]), (1, 1))
        self.assertEqual(tuple(ai.goals[i] for i in range(10, 14)), (0, 81, 0, 23))
        self.assertEqual(w.observe(1).stock, (200, 419, 477, 200))
        w.advance(until=4)
        self.assertEqual([u.kind for u in w.observe(1).own if c.is_ram(c.ids.get(u.kind))], ["battering_ram"])
        self.assertFalse(ai.state.approximations)

        # Highest rank's specification controls the purchase; low stock does
        # not justify silently substituting a cheaper obsolete rank.
        raw["types"]["battering_ram"]["cost"] = [0, 200, 150, 0]
        c = Catalog(Rules.from_dict(raw), index([("ram", 1258), ("battering_ram", 35)]))
        for age, name in ((2, "ram"), (3, None)):
            w = game(c, age, stock=(0, 160, 75, 0))
            ai = controller(c, w, "(defrule (can-train battering-ram-line) => (train battering-ram-line))")
            self.assertEqual([o.item for o in self.scan(ai, w)], [name] if name else [])

    def test_line_cli_and_direct_object_pay_and_complete_the_same_castle_rank(self):
        raw = profile().rules.export()
        for kind in ("ram", "battering_ram"):
            raw["types"][kind].update(age=1, producer="town_center", seconds=1)
        raw["types"]["ram"]["cost"] = [0, 300, 120, 0]  # deliberately unaffordable
        encoded = json.dumps(raw).encode()
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "rules.json").write_bytes(encoded)
            data = index([("ram", 1258), ("battering_ram", 35)])
            data["rules_sha256"] = sha256(encoded).hexdigest()
            (d / "index.json").write_text(json.dumps(data), encoding="utf8")
            for token in ("battering-ram-line", "battering-ram"):
                (d / "train.per").write_text(f"(defrule (true) => (train {token}) (disable-self))", encoding="utf8")
                result = subprocess.run([sys.executable, "-B", "-E", "-S", "-m", "sim.per.host",
                                         "probe", str(d), "train.per", "--rules", str(d/"rules.json"),
                                         "--catalog", str(d/"index.json"), "--seconds", "3"],
                                        capture_output=True, text=True, timeout=20,
                                        cwd=Path(__file__).resolve().parents[2])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["accepted"], {"train/battering_ram": 1})
                self.assertEqual([e["item"] for e in report["completed"]], ["battering_ram"])
                self.assertFalse(report["blocked"] or report["rejected"] or report["approximations"])
                self.assertEqual(tuple(a-b for a, b in zip(report["initial_stock"], report["final_stock"])),
                                 (0, 81, 23, 0))

    def test_attack_now_prefers_building_for_either_bound_ram_id(self):
        from sim.match import openings
        from sim.tests.test_host_groups import SEND
        c = profile()
        for kind in ("ram", "battering_ram"):
            w = game(c)
            actor = w.spawn(1, kind, (18.5, 13.5))
            house = w.spawn(2, "house", (20, 13))
            w.spawn(2, "villager", (18.5, 15.5))
            ai = HostController(script("(defrule (true) => " + SEND + " (disable-self))"),
                                Seat(1, w.grid.rows, {1:(4, 4), 2:(31, 20)}), catalog=c,
                                book=dict(openings(), script_groups=True), allow_approximate=True)
            self.assertEqual(self.scan(ai, w), (Order(actor, "attack", w.contact_id(1, house)),))

    def test_report_with_noncanonical_bound_name_and_without_identity(self):
        from sim.raid_report import RaidSampler
        raw = Rules.load().export()
        raw["types"]["unit_35"] = dict(raw["types"]["ram"])
        c = Catalog(Rules.from_dict(raw), index([("unit_35", 35)]))
        w = game(c)
        actor = w.spawn(1, "unit_35", (6, 8))
        ai = controller(c, w, "(defrule (true) => (up-get-fact unit-type-count battering-ram-line 1))")
        self.assertFalse(self.scan(ai, w))
        self.assertEqual(ai.goals[1], 1)
        unknown = summarize(w)
        for side in (unknown["players"]["1"], next(t for t in unknown["teams"].values() if t["rams"].get("identity_status"))):
            self.assertIsNone(side["rams"]["total"])
            self.assertIsNone(side["rams"]["end_snapshot"]["alive"])
            self.assertEqual(side["rams"]["unresolved_kinds"], ["unit_35"])
        sampler = RaidSampler(catalog=c)
        sampler(w)
        for r in (summarize(w, catalog=c), summarize(w, samples=sampler),
                  summarize(w, samples=sampler.export(), catalog=c)):
            mine = r["players"]["1"]
            self.assertEqual((mine["siege"]["total"], mine["rams"]["total"], mine["rams"]["end_snapshot"]["alive"]),
                             (1, 1, 1))
            self.assertEqual(mine["rams"]["units"][0]["id"], actor)
        with self.assertRaisesRegex(ValueError, "sample ram catalog"):
            summarize(w, samples=sampler.export())
        with self.assertRaisesRegex(ValueError, "catalog and world rules differ"):
            summarize(w, catalog=Catalog())

    @staticmethod
    def previous_sample(doc, *, pre_catalog=False, omit_kind=None):
        # Reproduce the older on-disk formats without importing Git history at test time.
        old = json.loads(json.dumps(doc))
        bind = old["binding"]
        del bind["ram_policy"], bind["ram_policy_digest"]
        if pre_catalog:
            del bind["ram_catalog"]
        if omit_kind:
            for row in old["samples"]:
                row["rams"] = [u for u in row["rams"] if u["kind"] != omit_kind]
        raw = json.dumps(old["samples"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        bind["samples_digest"] = sha256(raw.encode()).hexdigest()
        return old

    def test_historical_empty_ram_rows_recovered_from_independent_siege_observations(self):
        from sim.raid_report import RaidSampler
        c = profile()
        w = game(c)
        actor = w.spawn(1, "battering_ram", (6, 8))
        names, builtin = RaidSampler(), RaidSampler(catalog=Catalog(c.rules))
        for tick in range(3):
            names(w)
            builtin(w)
            if tick < 2:
                w.step()
        a, b = names.export(), builtin.export()
        for doc, mode in ((a, "canonical_names"), (b, "builtin_catalog")):
            self.assertEqual(doc["binding"]["ram_policy"], dict(version=1, mode=mode, index=None))
        old = self.previous_sample(a, pre_catalog=True, omit_kind="battering_ram")
        self.assertEqual([len(r["rams"]) for r in old["samples"]], [0, 0, 0])
        self.assertEqual([len(r["rams"]) for r in b["samples"]], [0, 0, 0])
        for doc, expected in ((old, "reclassified_from_siege"),
                              (self.previous_sample(a), "reclassified_from_siege"),
                              (self.previous_sample(b), "reclassified_from_siege"),
                              (b, "reclassified_from_siege"), (a, "recorded")):
            before = json.dumps(doc, sort_keys=True)
            rep = summarize(w, samples=doc)
            self.assertEqual(json.dumps(doc, sort_keys=True), before)
            self.assertEqual(rep["sampling"]["binding"]["status"], "verified")
            self.assertEqual(rep["sampling"]["ram_classification"]["status"], expected)
            player = rep["players"]["1"]
            self.assertEqual(player["rams"]["idle_duration"]["idle_unit_samples"], 3)
            self.assertEqual(player["siege"]["idle_duration"]["idle_unit_samples"], 3)
            unit, = player["rams"]["units"]
            self.assertEqual((unit["id"], unit["sampled_activity"]["idle_samples"]), (actor, 3))
        # Equal null fingerprints do not imply equal source strategies; a relabeled
        # current export must not pass validation against unaltered sample binding.
        b["binding"]["ram_policy"]["mode"] = "canonical_names"
        with self.assertRaisesRegex(ValueError, "ram classification"):
            summarize(w, samples=b)

    def test_incomplete_legacy_activity_is_unknown_not_zero_without_losing_proven_damage(self):
        from sim.raid_report import RaidSampler
        c = profile()
        w = game(c)
        actor = w.spawn(1, "battering_ram", (18.5, 13.5))
        house = w.spawn(2, "house", (20, 13))
        sampler = RaidSampler()
        sampler(w)
        w.issue({1: (Order(actor, "attack", w.contact_id(1, house)),)})
        hp = w.units[house].hp
        for _ in range(64):
            w.step()
            sampler(w)
            if w.units[house].hp < hp:
                break
        actual = hp - w.units[house].hp
        self.assertGreater(actual, 0)
        ref = summarize(w, samples=sampler)["players"]["1"]
        # Valid old-format binding, but independent siege observations are missing
        # for a tick in the actor's witnessed lifetime. Other metrics remain usable.
        doc = sampler.export()
        doc["samples"][0]["siege"] = []
        bad = self.previous_sample(doc, pre_catalog=True, omit_kind="battering_ram")
        report = summarize(w, samples=bad)
        self.assertEqual(report["sampling"]["binding"], {"status": "unknown", "unverified": ["ram_classification", "siege_activity"]})
        player = report["players"]["1"]
        rams = player["rams"]
        self.assertEqual((rams["total"], rams["end_snapshot"]["alive"]), (1, 1))
        self.assertEqual(rams["enemy_building_damage"]["actual"], actual)
        self.assertEqual(rams["idle_duration"]["status"], "unknown")
        self.assertIsNone(rams["idle_duration"]["idle_unit_samples"])
        self.assertIsNone(rams["units"][0]["sampled_activity"]["idle_samples"])
        self.assertIsNone(player["siege"]["idle_duration"]["idle_unit_samples"])
        self.assertEqual(player["exposure_and_pursuit"], ref["exposure_and_pursuit"])
        self.assertEqual(player["siege"]["enemy_building_damage"], ref["siege"]["enemy_building_damage"])

    def test_legacy_siege_and_ram_evidence_have_independent_membership_and_value_checks(self):
        from sim.raid_report import RaidSampler
        raw = profile().rules.export()
        raw["types"]["mangonel"] = dict(raw["types"]["ram"])
        w = game(Catalog(Rules.from_dict(raw)))
        ram = w.spawn(1, "battering_ram", (6, 8))
        other = w.spawn(1, "mangonel", (8, 8))
        sampler = RaidSampler()
        for tick in range(3):
            sampler(w)
            if tick < 2:
                w.step()
        for name, change, wanted in (
            ("missing-other", lambda rows, a, b: rows.remove(b), (3, None)),
            ("duplicate-other", lambda rows, a, b: rows.append(dict(b)), (3, None)),
            ("bad-other-verb", lambda rows, a, b: b.update(order_verb="not-an-order"), (3, None)),
            ("missing-ram", lambda rows, a, b: rows.remove(a), (None, None)),
            ("missing-order", lambda rows, a, b: a.update(order_verb=None), (None, None)),
            ("bad-flag", lambda rows, a, b: a.update(blocked="false"), (None, None)),
            ("wrong-actor", lambda rows, a, b: a.update(id=other), "refuse"),
            ("valid", lambda rows, a, b: None, (3, 6)),
        ):
            with self.subTest(name=name):
                doc = sampler.export()
                rows = doc["samples"][1]["siege"]
                a, b = (next(e for e in rows if e["id"] == uid) for uid in (ram, other))
                change(rows, a, b)
                old = self.previous_sample(doc, pre_catalog=True, omit_kind="battering_ram")
                if wanted == "refuse":
                    with self.assertRaisesRegex(ValueError, "unit history"):
                        summarize(w, samples=old)
                    continue
                r = summarize(w, samples=old)
                status = r["sampling"]["binding"]["status"]
                self.assertEqual(status, "verified" if None not in wanted else "unknown")
                player = r["players"]["1"]
                for group, expected in zip(("rams", "siege"), wanted):
                    evidence = player[group]["idle_duration"]
                    self.assertEqual(evidence["idle_unit_samples"], expected)
                    self.assertEqual(evidence["active_unit_samples"], 0 if expected is not None else None)
                self.assertEqual((player["rams"]["total"], player["siege"]["total"]), (1, 2))
        # Periodic samples are evidence only for ticks recorded, never all intervening ticks.
        doc = sampler.export()
        doc["samples"].pop(1)
        old = self.previous_sample(doc, pre_catalog=True, omit_kind="battering_ram")
        r = summarize(w, samples=old)
        self.assertEqual(r["sampling"]["coverage"], "periodic")
        self.assertEqual(r["players"]["1"]["rams"]["idle_duration"]["idle_unit_samples"], 2)
        self.assertIsNone(r["players"]["1"]["rams"]["idle_duration"]["idle_unit_seconds"])
