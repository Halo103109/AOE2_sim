"""The table of audited conversions by Build. Public synthetic data only.

188329 is the only real row, and its files are not in this repository. Every other Build here
exists inside this test process, and says nothing about a real game version.
"""
from __future__ import annotations

from argparse import Namespace
from contextlib import chdir, redirect_stderr
from copy import deepcopy
from dataclasses import FrozenInstanceError, fields, replace
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import converted
from sim.rules import Rules, digest
from sim.studio.archive import Store
from sim.studio.room import Room
from sim.studio.scenes import build
from sim.tests import studio_standin as standin
from sim.tests.test_host_civs import toy

REAL = converted.ProfilePin(
    build=188329,
    rules_sha256="02d7d0dd0c1b8c9a21fe63f88185b1c8cf659e550277a1bf2e76cb50d5c27c82",
    opening_sha256="acc8b1d5bf26dac995cdbe29312482e86eadbf95865c295b182a99d545299209",
    systems_sha256="8e848f75c99d9583407997719b17aaf6ae367d99aa3a89d4866a6988414f51a0",
    index_sha256="3f449ea2eab25f0898f4e864afb0fd08cb6658043a4670b9536f9c80bab3e692",
    civilizations_sha256="37727884d5c54799dfc85f7bb53a41ba5564a61e8b48c17ef3f2efc5cb2c10d5",
    relative_path="live-v1",
    label="DAT 188329 · 联合转换档",
)
OLD, NEW = 999001, 999002
NAMES = dict(rules="rules.json", opening="openings.json", systems="systems.json", index="lookup.json",
             civilizations="civilizations.json")
MATCH = dict(mode="match", seed=11, limit_s=60, spacing=30, seats=[{}, {}])


def documents(number):
    """Five synthetic files. OLD has the public stand-in's content, NEW differs in every file."""
    rules = json.loads((standin.SIM / "standard.json").read_text(encoding="utf8"))
    opening, systems, index = deepcopy(standin.BOOK), deepcopy(standin.SYSTEMS), deepcopy(standin.INDEX)
    if number == NEW:
        rules["label"] = "合成规则"
        rules["types"].setdefault("archer", {})["hp"] = 31
        opening["stock"][0] += 1
        systems["synthetic"] = NEW
        index["rules_sha256"] = Rules.from_dict(rules).fingerprint
    return dict(rules=rules, opening=opening, systems=systems, index=index,
                civilizations=dict(labels=[f"合成 {number}"]))


DOCS = {number: documents(number) for number in (OLD, NEW)}


def pin(number, **changes):
    data = DOCS[number]
    values = dict(build=number, rules_sha256=Rules.from_dict(data["rules"]).fingerprint,
                  **{f"{key}_sha256": digest(data[key]) for key in NAMES if key != "rules"},
                  relative_path=f"synthetic-{number}", label="合成档")
    return converted.ProfilePin(**{**values, **changes})


def write(folder, data):
    folder.mkdir(parents=True, exist_ok=True)
    for key, name in NAMES.items():
        (folder / name).write_text(json.dumps(data[key], ensure_ascii=False), encoding="utf8")
    return folder


class Registry(unittest.TestCase):
    def test_188329_is_the_only_row_and_is_unchanged(self):
        self.assertEqual(dict(converted.PROFILE_PINS), {188329: REAL})
        self.assertEqual(converted.profile_pin(188329), REAL)
        self.assertEqual(converted.DEFAULT_BUILD, 188329)
        self.assertEqual((converted.LIVE, converted.BOOK, converted.WEAPONS, converted.INDEX, converted.CIVS),
                         (REAL.rules_sha256, REAL.opening_sha256, REAL.systems_sha256, REAL.index_sha256,
                          REAL.civilizations_sha256))
        self.assertEqual(converted.TITLES, {REAL.rules_sha256: REAL.label})

    def test_table_and_rows_are_read_only(self):
        with self.assertRaises(TypeError):
            converted.PROFILE_PINS[NEW] = pin(NEW)
        with self.assertRaises(TypeError):
            del converted.PROFILE_PINS[188329]
        for name in ("update", "setdefault", "pop", "clear"):
            self.assertFalse(hasattr(converted.PROFILE_PINS, name))
        with self.assertRaises(FrozenInstanceError):
            converted.PROFILE_PINS[188329].rules_sha256 = "0" * 64
        converted._registry(REAL, pin(NEW))     # building a table does not register anything
        self.assertEqual(dict(converted.PROFILE_PINS), {188329: REAL})

    def test_unknown_build_has_no_fallback(self):
        for value in (188328, 188330, 0, -1, NEW):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "没有已核验的转换档"):
                converted.load_build(value)
        for value in ("188329", 188329.0, True, None, "live-v1", REAL):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "必须是整数"):
                converted.load_build(value)

    def test_rows_are_checked(self):
        bad = [dict(build=v) for v in (0, True, "999002")]
        bad += [dict(relative_path=v) for v in ("", ".", "..", "/abs", "../x", "a/b", "a\\b", "C:", "Live-V1",
                                               "live-v1", "x.", "x\n", None)]
        bad += [{f"{key}_sha256": v} for key in NAMES for v in ("", "A" * 64, "0" * 63, "0" * 64 + "\n", None)]
        bad += [dict(label=" "), dict(label=None)]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(ValueError):
                pin(NEW, **change)
        with self.assertRaisesRegex(ValueError, "live-v1"):
            replace(REAL, relative_path="other")        # 188329 cannot be moved either

    def test_rows_cannot_share_build_folder_or_rules(self):
        old = pin(OLD)
        for change in (dict(build=OLD), dict(relative_path=old.relative_path), dict(rules_sha256=old.rules_sha256)):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "duplicate"):
                converted._registry(old, pin(NEW, **change))


class Selection(unittest.TestCase):
    """Two synthetic rows beside the real one, in this process only."""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(converted, "PROFILE_PINS",
                                       converted._registry(REAL, pin(OLD), pin(NEW))))
        self.folders = {n: write(self.root / f"synthetic-{n}", DOCS[n]) for n in (OLD, NEW)}

    def test_each_build_gets_its_own_five_documents(self):
        for number in (OLD, NEW):
            found = converted.load_build(number, self.root)
            data = DOCS[number]
            self.assertEqual((found.pin, found.folder), (pin(number), self.folders[number]))
            self.assertEqual(found.rules.fingerprint, Rules.from_dict(data["rules"]).fingerprint)
            for key in ("opening", "systems", "index", "civilizations"):
                self.assertEqual(getattr(found, key), data[key])
            for mode, key in (("match", "opening"), ("arena", "systems")):
                pair = found.pair(mode)
                self.assertEqual((pair.rules, pair.options), (found.rules, data[key]))
                self.assertEqual((pair.rules_path, pair.options_path),
                                 (self.folders[number] / "rules.json", self.folders[number] / NAMES[key]))
            with self.assertRaises(ValueError):
                found.pair("scenario")

    def test_configured_folder_is_used(self):
        with patch.dict(os.environ, {converted.KEY: str(self.root)}):
            self.assertEqual(converted.load_build(NEW).pin.build, NEW)

    def test_every_missing_or_swapped_document_is_refused(self):
        for number, other in ((OLD, NEW), (NEW, OLD)):
            for key, name in NAMES.items():
                path = self.folders[number] / name
                raw = path.read_bytes()
                with self.subTest(build=number, name=name):
                    path.unlink()
                    with self.assertRaisesRegex(ValueError, "缺少 Build"):
                        converted.load_build(number, self.root)
                    path.write_bytes((self.folders[other] / name).read_bytes())
                    with self.assertRaisesRegex(ValueError, f"Build {number} 不符"):
                        converted.load_build(number, self.root)
                    for broken in (b"", b"[]", b"{}", b"\xff"):
                        path.write_bytes(broken)
                        with self.assertRaisesRegex(ValueError, f"Build {number}"):
                            converted.load_build(number, self.root)
                path.write_bytes(raw)
            self.assertEqual(converted.load_build(number, self.root).pin.build, number)

    def test_folder_name_and_label_prove_nothing(self):
        write(self.folders[NEW], DOCS[OLD])
        with self.assertRaisesRegex(ValueError, "规则与已核验"):
            converted.load_build(NEW, self.root)
        rules = deepcopy(DOCS[OLD]["rules"])
        rules["label"] = DOCS[NEW]["rules"]["label"]
        write(self.folders[NEW], dict(DOCS[NEW], rules=rules))
        with self.assertRaisesRegex(ValueError, "规则与已核验"):
            converted.load_build(NEW, self.root)

    def test_in_memory_documents_are_checked_the_same_way(self):
        def given(number, **changes):
            data = dict(DOCS[number], rules=Rules.from_dict(DOCS[number]["rules"]))
            return {**data, **changes}

        self.assertEqual(converted.verify_build(NEW, **given(NEW)), pin(NEW))
        with self.assertRaises(ValueError):
            converted.verify_build(OLD, **given(NEW))
        for key in NAMES:
            for value in (given(OLD)[key], None, {}):
                with self.subTest(key=key, value=type(value)), self.assertRaisesRegex(ValueError, "不符"):
                    converted.verify_build(NEW, **given(NEW, **{key: value}))

    def test_index_must_name_the_rules_even_if_its_digest_is_pinned(self):
        with patch.object(converted, "PROFILE_PINS",
                          converted._registry(pin(NEW, index_sha256=digest(DOCS[OLD]["index"])))):
            data = dict(DOCS[NEW], rules=Rules.from_dict(DOCS[NEW]["rules"]), index=DOCS[OLD]["index"])
            with self.assertRaisesRegex(ValueError, "没有绑定"):
                converted.verify_build(NEW, **data)


class DefaultPath(unittest.TestCase):
    """Studio, commands and restore stay on the default group, whatever else is registered."""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(standin.pinned())
        standin.write(self.root)
        default = converted.profile_pin(188329)
        self.enterContext(patch.object(converted, "PROFILE_PINS", converted._registry(default, pin(NEW))))
        write(self.root / f"synthetic-{NEW}", DOCS[NEW])
        self.new = converted.load_build(NEW, self.root)
        self.old = {mode: converted.load(mode, self.root) for mode in ("match", "arena")}

    def test_a_newer_row_does_not_move_the_default(self):
        for mode, options in (("match", standin.BOOK), ("arena", standin.SYSTEMS)):
            self.assertEqual(self.old[mode].rules.fingerprint, standin.RULES.fingerprint)
            self.assertEqual(self.old[mode].options, options)
            self.assertEqual(self.old[mode].rules_path, self.root / "live-v1" / "rules.json")
        self.assertEqual(converted.script_catalog(self.old["match"])[1], tuple(standin.CIVS["labels"]))

    def test_stand_in_pins_never_pass_as_the_real_build(self):
        # Restoring the real registry rejects the entire stand-in, even with the
        # test process's module-level mode digests left in place.
        with patch.object(converted, "PROFILE_PINS", converted._registry(REAL)):
            self.assertNotEqual(converted.LIVE, converted.profile_pin(188329).rules_sha256)
            with self.assertRaisesRegex(ValueError, "规则与已核验的 Build 188329 不符"):
                converted.load_build(188329, self.root)
            for mode in ("match", "arena"):
                with self.assertRaisesRegex(ValueError, "规则与已核验的 Build 188329 不符"):
                    converted.load(mode, self.root)

    def test_default_modes_refuse_each_missing_or_foreign_document(self):
        for key, name in NAMES.items():
            path = self.root / "live-v1" / name
            saved = path.read_bytes()
            try:
                for version in (None, DOCS[NEW][key]):
                    if version is None:
                        path.unlink()
                    else:
                        path.write_text(json.dumps(version), encoding="utf8")
                    for mode in ("match", "arena"):
                        with self.subTest(mode=mode, file=key, missing=version is None):
                            with self.assertRaises(ValueError):
                                converted.load(mode, self.root)
                            with patch.dict(os.environ, {converted.KEY: str(self.root)}):
                                with self.assertRaises(ValueError):
                                    converted.configured(mode, Namespace(rules=None))
            finally:
                path.write_bytes(saved)

    def test_only_the_new_folder_or_new_files_in_the_old_folder_are_refused(self):
        with TemporaryDirectory() as folder:
            write(Path(folder) / f"synthetic-{NEW}", DOCS[NEW])
            for mode in ("match", "arena"):
                with self.assertRaisesRegex(ValueError, "缺少转换档"):
                    converted.load(mode, folder)
            write(Path(folder) / "live-v1", DOCS[NEW])
            for mode in ("match", "arena"):
                with self.assertRaisesRegex(ValueError, "规则指纹不符"):
                    converted.load(mode, folder)

    def test_formal_admission_refuses_the_other_build(self):
        match, arena = self.new.pair("match"), self.new.pair("arena")
        old = self.old
        for mode, pair in (("match", match), ("arena", arena)):
            with self.assertRaisesRegex(ValueError, "规则指纹不符"):
                converted.verified(mode, pair.rules, pair.options)
            with self.assertRaisesRegex(ValueError, "机制配置指纹不符"):
                converted.verified(mode, old[mode].rules, pair.options)
        for reader in (converted.load_index, converted.script_catalog):
            with self.assertRaisesRegex(ValueError, "版本不符"):
                reader(match)
        for reader in (converted.resolve_wildlife, converted.wildlife_opening):
            for mode in (None, "illustrative", "converted", "release_only"):
                with self.assertRaisesRegex(ValueError, "规则指纹不符"):
                    reader(match, mode=mode)
        with self.assertRaisesRegex(ValueError, "不是已核验"):
            converted.named_profiles({"new": DOCS[NEW]["rules"]})
        self.assertEqual(len(converted.bind_jobs([dict(mode="match")], old["match"], old["arena"])), 1)
        for pairs in ((match, arena), (match, old["arena"]), (old["match"], arena)):
            with self.assertRaisesRegex(ValueError, "规则指纹不符"):
                converted.bind_jobs([], *pairs)
        with self.assertRaisesRegex(ValueError, "指纹不符"):
            converted.bind_jobs([dict(mode="match", book=match.options)], old["match"], old["arena"])

    def test_commands_refuse_the_other_build(self):
        folder = self.new.folder
        with patch.dict(os.environ, {converted.KEY: str(self.root)}):
            args = Namespace(rules=None, book=None)
            converted.configured("match", args)
            self.assertEqual(args.rules, self.root / "live-v1" / "rules.json")
            with self.assertRaisesRegex(ValueError, "拒绝替换规则"):
                converted.configured("match", Namespace(rules=folder / "rules.json", book=None))
            with self.assertRaisesRegex(ValueError, "机制配置指纹不符"):
                converted.configured("match", Namespace(rules=None, book=folder / "openings.json"))
            with self.assertRaisesRegex(ValueError, "机制配置指纹不符"):
                converted.configured("arena", Namespace(rules=None, systems=folder / "systems.json"))

    def test_commands_offer_no_build_option(self):
        from sim.__main__ import main as sim
        from sim.studio.__main__ import main as studio
        with chdir(self.root):
            for main, argv in ((sim, ["match", "--build", str(NEW)]), (studio, ["--build", str(NEW)])):
                error = StringIO()
                with (self.subTest(argv=argv), patch("sys.argv", ["sim", *argv]), redirect_stderr(error),
                      self.assertRaises(SystemExit) as stop):
                    main()
                self.assertEqual(stop.exception.code, 2)
                self.assertIn("unrecognized arguments", error.getvalue())

    def test_replays_and_points_never_cross_builds(self):
        """Also with the default moved to NEW, as a careless later release could do."""
        old = self.old
        new = {mode: self.new.pair(mode) for mode in ("match", "arena")}
        moved = dict(LIVE=pin(NEW).rules_sha256, BOOK=pin(NEW).opening_sha256, WEAPONS=pin(NEW).systems_sha256,
                     INDEX=pin(NEW).index_sha256, CIVS=pin(NEW).civilizations_sha256)
        store = Store(self.root / "replays")

        def send(room, op, **data):
            return room.command(dict(id=1, op=op, **data))

        def record(profiles):
            room = Room(profiles, store)
            send(room, "load", config=MATCH)
            room.battle.advance(4, sampled=room.sample)
            name = send(room, "save")["saved"]
            return name, json.loads(store.read(name))["meta"]

        def refused(profiles, name, text):
            before = {p.name: p.read_bytes() for p in store.root.iterdir()}
            room = Room(profiles, store)
            with self.assertRaisesRegex(ValueError, text):
                send(room, "branch", replay=name, tick=4)
            self.assertIsNone(room.battle)
            self.assertEqual({p.name: p.read_bytes() for p in store.root.iterdir()}, before)

        first, meta = record(old)
        self.assertEqual((meta["rules"], meta["provenance"]), (standin.RULES.fingerprint, standin.TITLE))
        with self.assertRaisesRegex(ValueError, "规则指纹不符"):
            build(MATCH, new["match"])
        refused(new, first, "规则指纹不符")
        with (patch.multiple(converted, **moved),
              patch.dict(converted.TITLES, {moved["LIVE"]: pin(NEW).label})):
            second, meta = record(new)
            self.assertEqual(meta["rules"], moved["LIVE"])
            refused(new, first, "与原对局不同")
            refused(old, first, "规则指纹不符")
        refused(old, second, "与原对局不同")
        room = Room(old, store)
        self.assertEqual(send(room, "branch", replay=first, tick=4)["status"]["tick"], 4)


class Agreement(unittest.TestCase):
    """Explicit and default selection of one folder give the same content."""

    def assert_same_pair(self, first, second):
        # Rules has no equality of its own, and two loads give two objects. Compare what they hold.
        self.assertEqual(first.rules.fingerprint, second.rules.fingerprint)
        self.assertEqual(digest(first.rules.export()), digest(second.rules.export()))
        for field in fields(converted.Converted):
            if field.name != "rules":
                self.assertEqual(getattr(first, field.name), getattr(second, field.name), field.name)

    def assert_selection_agrees(self, root):
        found = converted.load_build(188329, root)
        for mode in ("match", "arena"):
            with self.subTest(mode=mode):
                self.assert_same_pair(found.pair(mode), converted.load(mode, root))
        pair = found.pair("match")
        self.assertEqual(found.index, converted.load_index(pair))
        catalog, labels = converted.script_catalog(pair)
        self.assertEqual(labels, tuple(found.civilizations["labels"]))
        self.assertEqual(catalog.digest, converted.script_catalog(converted.load("match", root))[0].digest)
        return found


class PublicAgreement(Agreement):
    """The checks of ``Local`` on a small public folder. Its digests stand in for the real ones here only."""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        table = toy()
        self.data = dict(DOCS[OLD], index=dict(table["index"], rules_sha256=standin.RULES.fingerprint),
                         civilizations=dict(table["civilizations"], labels=table["labels"]))
        write(self.root / "live-v1", self.data)
        row = replace(pin(OLD), build=188329, relative_path="live-v1", label=standin.TITLE,
                      index_sha256=digest(self.data["index"]),
                      civilizations_sha256=digest(self.data["civilizations"]))
        self.enterContext(standin.pinned())
        self.enterContext(patch.multiple(converted, PROFILE_PINS=converted._registry(row),
                                         INDEX=row.index_sha256, CIVS=row.civilizations_sha256))

    def test_explicit_and_default_selection_agree(self):
        found = self.assert_selection_agrees(self.root)
        self.assertEqual(found.civilizations["labels"], ["britons", "byzantines", "example"])
        self.assertIsNot(found.rules, converted.load("match", self.root).rules)

    def test_comparison_notices_every_field(self):
        pair = converted.load("match", self.root)
        changed = dict(rules=Rules.from_dict(DOCS[NEW]["rules"]), options=DOCS[NEW]["opening"],
                       rules_path=Path("x"), options_path=Path("x"), wildlife_path=Path("x"))
        self.assertEqual(set(changed), {field.name for field in fields(converted.Converted)})
        for name, value in changed.items():
            with self.subTest(name=name), self.assertRaises(AssertionError):
                self.assert_same_pair(pair, replace(pair, **{name: value}))


@unittest.skipUnless(os.environ.get("AOE2_TEST_PROFILES"), "set AOE2_TEST_PROFILES to local live-v1 parent")
class Local(Agreement):
    def test_explicit_and_default_selection_agree(self):
        self.assert_selection_agrees(Path(os.environ["AOE2_TEST_PROFILES"]).resolve())


if __name__ == "__main__":
    unittest.main()
