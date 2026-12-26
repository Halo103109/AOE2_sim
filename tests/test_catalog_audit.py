"""Public fixtures exercise audit failure boundaries. Real acceptance is opt-in."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from sim import Grid, Slot, World, converted
from sim.economy import audit as audit_ledger
from sim.match import openings
from sim.per import Seat
from sim.per.host_catalog import Catalog
from sim.per.host_controller import HostController
from sim.rules import Rules, digest
from sim.tests.test_host_civs import toy
from sim.tests.test_host_vm import script
from tools import catalog_audit


def fixture():
    """A small local fixture with a collapsed rank and a stale row, no private data."""
    raw = Rules.load().export()
    raw["civilizations"] = {"britons": {}, "italians": {"disabled": ["ram"]}}
    rules = Rules.from_dict(raw)
    catalog = Catalog(rules)
    sample = toy()
    civilizations = dict(sample["civilizations"], labels=["britons"])
    index = sample["index"]
    index.update(rules_sha256=rules.fingerprint, build=123, calibrated=False, unit_keys={},
                 tech_keys={}, excluded_units={"1258": "canonical_form"}, units={})
    for i, k in enumerate(rules.types, 3000):
        uid = catalog.ids.get(k, i)
        index["unit_keys"][f"id{uid}"] = k
        index["units"][str(uid)] = dict(key=k, available_in_rules=True)
        index["types"][k] = dict(id=uid, frame_delay=0, blast_radius100=0, blast_level=0)
    index["unit_keys"]["id1258"] = "ram"
    index["units"]["1258"] = dict(key="ram", available_in_rules=False, producer_id=49, age=3)
    index["units"]["35"]["other_form_of"] = 1258
    index["lines"]["-291"] = [dict(id=i, key="ram") for i in (1258, 35)]
    index["types"]["ram"]["notes"] = ["no_animation_delay_assumed_zero"]
    index["units"][str(catalog.ids["house"])].update(key=None, available_in_rules=False)
    for i, k in enumerate(rules.techs, 5000):
        index["techs"][k] = dict(id=i)
        index["tech_keys"][f"tech{i}"] = k
        index["research"][str(i)] = dict(key=k)
    index["civilizations"] = {
        "britons": dict(id=1, visible_units=[1258], visible_techs=[101]),
        "italians": dict(id=19, visible_units=[], visible_techs=[]),
    }
    return {"rules.json": rules.export(), "lookup.json": index, "civilizations.json": civilizations,
            "openings.json": openings(), "systems.json": {}}


class AuditTests(TestCase):
    def setUp(self):
        self.files = fixture()
        self.publish()

    def publish(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "sensitive-profile"
        self.base = self.root / "live-v1"
        self.base.mkdir(parents=True)
        pins = {}
        for name, data in self.files.items():
            (self.base / name).write_text(json.dumps(data), encoding="utf-8")
            pins[name] = digest(data)
        self.enterContext(patch.multiple(converted, LIVE=pins["rules.json"], INDEX=pins["lookup.json"],
                                         CIVS=pins["civilizations.json"], BOOK=pins["openings.json"],
                                         WEAPONS=pins["systems.json"]))

    def check_private(self, report):
        self.assertIs(report["training_eligible"], False)
        body = json.dumps(report)
        for marker in ("sensitive-profile", "private-value", "Traceback"):
            self.assertNotIn(marker, body)

    def test_controlled_host_counts_distinct_actors_and_exposes_the_fallback(self):
        original = {p: p.read_bytes() for p in self.base.iterdir()}
        report = catalog_audit.audit(self.root)
        self.check_private(report)
        self.assertEqual(report["status"], "measured")
        self.assertNotIn("details", report)
        self.assertNotIn("britons", json.dumps(report))
        self.assertFalse(report["source_dat_verified"])
        self.assertEqual(report["forms"]["row_disagreements"], 1)
        self.assertEqual(report["tree"]["mapped"], 1)
        self.assertEqual(report["tree"]["direct_per_ids"], 0)
        ram = report["ram"]
        self.assertEqual(ram["index_line"], [1258, 35])
        self.assertEqual(ram["per_line"], [35])
        self.assertEqual(ram["canonical_ids"]["1258"], 35)
        self.assertEqual(ram["probe"]["counts"]["1258"], 0)
        self.assertEqual(ram["probe"]["counts"]["-291"], 1)
        self.assertEqual(ram["probe"]["unavailable_queries"]["1258"], 1)
        details = catalog_audit.audit(self.root, details=True).pop("details")
        self.assertEqual(details["forms"]["35"]["other_form_of"], 1258)
        self.assertIsNone(details["forms"]["1258"]["per_type"])
        self.assertFalse(details["civilizations"]["italians"]["script_label"])
        self.assertEqual(details["civilizations"]["italians"]["disabled_types"], ["ram"])
        self.assertEqual(details["types"]["ram"]["producers"], ["workshop"])
        self.assertEqual({p: p.read_bytes() for p in self.base.iterdir()}, original)

    def test_all_five_pins_required_and_no_file_or_error_leak(self):
        cases = [(b'{"private-value":1}', "digest_mismatch"),
                 (b'{"private-value":0,"private-value":0}', "invalid_json"),
                 (b'{"bad":NaN}', "invalid_json"), (b'\xff', "invalid_json"),
                 (b'["private-value"]', "invalid_document")]
        for i, (raw, reason) in enumerate(cases):
            with self.subTest(case=i):
                root = self.root / str(i)
                (root / "live-v1").mkdir(parents=True)
                for name in self.files:
                    (root / "live-v1" / name).write_bytes(raw)
                report = catalog_audit.audit(root, details=True)
                self.check_private(report)
                self.assertEqual(report["status"], "input_error")
                self.assertEqual(report["files"], {name: reason for name in self.files})
                self.assertNotIn("details", report)
                self.assertNotIn("rules", report)
        report = catalog_audit.audit(self.root / "missing")
        self.assertEqual(report["files"], {name: "missing" for name in self.files})

    def test_missing_metadata_is_not_a_measured_zero(self):
        item = self.files["lookup.json"]["types"]["ram"]
        for key in ("frame_delay", "blast_radius100", "blast_level"):
            del item[key]
        self.publish()
        report = catalog_audit.audit(self.root)
        self.assertEqual(report["combat"]["missing_frame_delay"], 1)
        self.assertEqual(report["combat"]["missing_blast_radius"], 1)
        # A loader default would conceal the missing field from Rules.fingerprint.
        raw = self.files["rules.json"]
        del raw["types"]["ram"]["windup"]
        self.assertEqual(Rules.from_dict(raw).fingerprint, converted.LIVE)
        (self.base / "rules.json").write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(catalog_audit.audit(self.root)["files"]["rules.json"], "digest_mismatch")

    def test_individually_pinned_but_inconsistent_files_fail(self):
        for issue in ("rules", "duplicate", "unknown", "label", "line", "wrong_rank"):
            with self.subTest(issue=issue):
                self.files = fixture()
                index = self.files["lookup.json"]
                if issue == "rules":
                    index["rules_sha256"] = "0" * 64
                elif issue == "duplicate":
                    index["types"]["house"]["id"] = 35
                elif issue == "unknown":
                    index["unit_keys"]["id1258"] = "private-value"
                elif issue == "line":
                    index["lines"]["-291"].append(dict(id=35, key="ram"))
                elif issue == "wrong_rank":
                    index["lines"]["-291"][0]["key"] = "house"
                else:
                    self.files["civilizations.json"]["labels"].append("private-value")
                self.publish()
                report = catalog_audit.audit(self.root, details=True)
                self.check_private(report)
                self.assertEqual(report["status"], "binding_error")
                self.assertEqual(report["failed_stage"], "per_catalog" if issue == "label" else "index")
                self.assertNotIn("details", report)

    def test_cli_honors_folder_and_rejects_partial_archive(self):
        output = StringIO()
        with redirect_stdout(output), patch.dict(os.environ, {converted.KEY: str(self.root)}):
            self.assertEqual(catalog_audit.main([]), 0)
        self.check_private(json.loads(output.getvalue()))
        (self.base / "civilizations.json").unlink()
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(catalog_audit.main(["--profiles", str(self.root)]), 1)
        self.check_private(json.loads(output.getvalue()))


@skipUnless(os.environ.get("AOE2_TEST_PROFILES"), "set AOE2_TEST_PROFILES to the live-v1 parent")
class LiveAuditTests(TestCase):
    def test_fish_trap_counts_in_per_despite_legacy_index_flag(self):
        pair = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        catalog, _ = converted.script_catalog(pair)
        grid = Grid(["." * 48] * 14 + ["~" * 48] * 14)
        world = World(grid, [Slot(1, age=3, civ="franks"), Slot(2)], rules=pair.rules,
                      systems=pair.options["systems"])
        seat = Seat(1, grid.rows, {1: (5, 7), 2: (40, 7)})
        world.spawn(1, "town_center", seat.home)
        world.spawn(2, "town_center", (40, 7))
        world.spawn(1, "fish_trap", (12.5, 20.5))
        ai = HostController(script("(defrule (true) => (up-get-fact building-type-count 199 1))"),
                            seat, catalog=catalog, book=pair.options)
        self.assertFalse(ai(world.observe(1)))
        self.assertEqual(ai.goals[1], 1)
        self.assertFalse(ai.approximation_counts)
        audit_ledger(world)

    def test_per_orders_pay_once_and_produce_only_an_unlocked_rank(self):
        pair = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        catalog, _ = converted.script_catalog(pair)
        cases = [
            ("franks", 2, 35, (), None),
            ("franks", 3, 1258, (), None),
            ("franks", 3, 35, (), "ram"),
            ("franks", 3, -291, (), "ram"),
            ("bengalis", 3, 35, (), None),
            ("franks", 4, 422, (), None),
            ("franks", 4, 422, ("tech96",), "capped_ram"),
            ("franks", 4, 548, ("tech96",), None),
            ("armenians", 4, 548, ("tech96", "tech255"), "siege_ram"),
            ("armenians", 4, -291, ("tech96", "tech255"), "siege_ram"),
        ]
        for civ, age, code, techs, expected in cases:
            with self.subTest(civ=civ, age=age, code=code, techs=techs):
                slot = Slot(1, age=age, stock=(2000,) * 4, civ=civ, techs=techs)
                world = World(Grid.plain(48, 28), [slot, Slot(2)], rules=pair.rules,
                              systems=pair.options["systems"], hz=2, trace=True)
                seat = Seat(1, world.grid.rows, {1: (5, 7), 2: (40, 20)})
                world.spawn(1, "town_center", seat.home)
                world.spawn(2, "town_center", (40, 20))
                world.spawn(1, "workshop", (14, 14))
                ai = HostController(script(f"(defrule (can-train {code}) => (train {code}))"),
                                    seat, catalog=catalog, book=pair.options, allow_approximate=True)
                stock = world.observe(1).stock
                orders = ai(world.observe(1))
                receipts = world.issue({1: orders})
                ai.acknowledge(world.tick, receipts)
                self.assertEqual(ai.approximation_counts, {"unavailable:object:1258": 1} if code == 1258 else {})
                if expected is None:
                    self.assertEqual(orders, ())
                    self.assertEqual(world.observe(1).stock, stock)
                else:
                    self.assertEqual([(o.verb, o.item) for o in orders], [("train", expected)])
                    self.assertEqual([r[-1] for r in receipts], [""])
                    spec = world.players[1].types[expected]
                    paid = tuple(n - cost for n, cost in zip(stock, spec.cost))
                    self.assertEqual(world.observe(1).stock, paid)
                    for _ in range(world.ticks(spec.seconds)):
                        world.step()
                    self.assertEqual([u.kind for u in world.observe(1).own if u.kind == expected], [expected])
                    self.assertEqual(world.observe(1).stock, paid)
                audit_ledger(world)

    def test_pinned_188329_form_counts_and_observed_host_queries(self):
        root = Path(os.environ["AOE2_TEST_PROFILES"])
        pair = converted.load("match", root)
        catalog, labels = converted.script_catalog(pair)
        report = catalog_audit.audit(root, details=True)
        self.assertEqual(report["status"], "measured")
        self.assertEqual(report["build"], 188329)
        self.assertFalse(report["training_eligible"] or report["source_dat_verified"] or report["calibrated"])
        self.assertEqual((report["forms"]["ids"], report["forms"]["mapped"]), (327, 183))
        self.assertEqual((report["tree"]["ids"], report["tree"]["mapped"]), (287, 144))
        self.assertEqual((report["rules"]["units"], report["rules"]["buildings"]), (114, 29))
        self.assertEqual((report["rules"]["techs"], report["rules"]["age_advances"]), (113, 3))
        self.assertEqual((report["combat"]["zero_windup"], report["combat"]["assumed_zero"]), (61, 16))
        self.assertEqual(report["civilizations"]["script_labels"], len(labels))
        details = report["details"]
        self.assertEqual(set(pair.rules.civilizations) - set(labels), {"italians"})
        self.assertEqual({i for i, row in details["forms"].items() if row["rule"] != row["row_key"]}, {"199"})
        self.assertEqual(details["forms"]["199"]["per_type"], "fish_trap")
        self.assertFalse(details["forms"]["199"]["available_in_rules"])
        self.assertEqual(details["forms"]["1258"]["visible_civs"], 52)
        self.assertEqual(details["forms"]["35"]["visible_civs"], 0)
        self.assertEqual(report["ram"]["per_line"], list(catalog.object_ids(-291)))
        self.assertEqual(report["ram"]["probe"]["counts"], {"1258": 0, "35": 1, "422": 1, "548": 1, "-291": 3})
        self.assertEqual(report["ram"]["probe"]["unavailable_queries"], {"1258": 1})
        for name, civ in pair.rules.civilizations.items():
            row = details["civilizations"][name]
            self.assertEqual(set(civ.disabled), set(row["disabled_types"] + row["disabled_techs"]))
