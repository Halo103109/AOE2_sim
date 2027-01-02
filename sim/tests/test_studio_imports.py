"""Import external PER+XS packages in Studio. Self-written scripts and public stand-in data only.

A pass says nothing about a real third-party package or about Build 188329.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from sim import converted
from sim.studio import imports
from sim.studio.battle import Battle
from sim.studio.imports import Conflict, Discovery, Library, guess, intake
from sim.studio.packages import registry
from sim.studio.scenes import build
from sim.tests import studio_standin as standin
from sim.tests.test_studio_parity import EXTRA, environment, server

ENTRY = b"""(load "Demo/econ")
(include "demo.xs")
; (load "only-a-comment")
(defrule (true) => (xs-script-call "Decide") (chat-local-to-self "(load \\"text\\")") (disable-self))
"""
DEMO = {
    "ai/Demo.ai": b"",
    "ai/Demo.per": ENTRY.replace(b' (chat-local-to-self "(load \\"text\\")")', b""),
    "ai/Demo/econ.per": b"(defrule (can-train villager) => (train villager))\n",
    "xs/demo.xs": b"void Decide(){ xsSetGoal(7, 3); }\n",
}
SIMPLE = b"(defrule (true) => (set-goal 1 1))\n"
# The active script is in xs/. More files, for maps that are never played here, are in other/.
SPLIT = {
    "ai/Split.per": b"""(include "active.xs")
#load-if-defined ISLANDS-MAP
(include "sea.xs")
(include "ships.xs")
#end-if
(defrule (true) => (xs-script-call "Decide") (disable-self))
""",
    "xs/active.xs": b"void Decide(){ xsSetGoal(7, 3); }\n",
    "other/sea.xs": b"void Sea(){}\n", "other/ships.xs": b"void Ships(){}\n",
}
OK = dict(status="ok", levels=[], gaps=[], missing=[])


def wire(kind, name, files, ignored=0):
    rows = files if isinstance(files, list) else list(files.items())
    head = dict(kind=kind, name=name, files=[[k, len(v)] for k, v in rows], ignored=ignored)
    return json.dumps(head).encode() + b"\n" + b"".join(v for _, v in rows)


def folder(files, name="Demo v0.1b"):
    return wire("folder", name, {f"{name}/{k}": v for k, v in files.items()})


def zipped(files, *, edit=None):
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        for name, data in files.items():
            info = ZipInfo(name)
            info.compress_type = ZIP_DEFLATED
            if edit:
                edit(info)
            archive.writestr(info, data)
    return stream.getvalue()


def archive(files, name="Demo v0.1b.zip", **options):
    data = zipped(files, **options)
    return wire("zip", name, {name: data})


class Intake(unittest.TestCase):
    def test_folder_and_zip_with_equal_scripts_have_one_digest(self):
        a = intake(folder(dict(DEMO, **{"readme.txt": b"x", "art.png": b"y"})))
        b = intake(archive(dict(reversed(DEMO.items()))))
        self.assertEqual(a.files, {k: v for k, v in DEMO.items() if not k.endswith(".ai")})
        self.assertEqual((a.digest, a.ignored, a.origin), (b.digest, 2, None))
        self.assertEqual(b.origin, sha256(zipped(dict(reversed(DEMO.items())))).hexdigest())

    def test_hostile_archives_are_refused(self):
        def link(info):
            info.create_system, info.external_attr = 3, (stat.S_IFLNK | 0o777) << 16

        def encrypted(raw):
            at = raw.index(b"PK\x01\x02")
            return raw[:at+8] + b"\x01" + raw[at+9:]

        good = {"a.per": SIMPLE}
        for name in ("../a.per", "/a.per", "x/../../a.per", "C:/a.per", "x\\..\\a.per", "x//a.per", "a.per "):
            with self.subTest(name=name), self.assertRaises(ValueError):
                intake(archive({**good, name: SIMPLE}))
            # A hostile name is refused even if that member would have been ignored.
            with self.subTest(name=name + ".txt"), self.assertRaises(ValueError):
                intake(archive({**good, name.strip() + "/../b.txt": b""}))
        for label, body in (
                ("case", archive({**good, "A.PER": SIMPLE})), ("link", archive(good, edit=link)),
                ("encrypted", wire("zip", "x.zip", {"x.zip": encrypted(zipped(good))})),
                ("truncated", wire("zip", "x.zip", {"x.zip": zipped(good)[:40]})),
                ("no scripts", archive({"a.txt": b""})), ("only xs", archive({"a.xs": b""}))):
            with self.subTest(label), self.assertRaises(ValueError):
                intake(body)

    def test_budgets_apply_to_declared_and_to_real_sizes(self):
        bomb = zipped({"a.per": SIMPLE, "b.per": b" " * 5000})
        with patch.object(imports, "MAX_INPUT", 4096), self.assertRaisesRegex(ValueError, "超过"):
            intake(wire("zip", "x.zip", {"x.zip": bomb}))
        # The same bomb, whose central directory claims a tiny member.
        size = (5000).to_bytes(4, "little")
        at = bomb.rindex(size)
        forged = bomb[:at] + (5).to_bytes(4, "little") + bomb[at+4:]
        with patch.object(imports, "MAX_INPUT", 4096), self.assertRaises(ValueError):
            intake(wire("zip", "x.zip", {"x.zip": forged}))
        with patch.object(imports, "MAX_FILES", 2):
            for make in (folder, archive):
                with self.assertRaisesRegex(ValueError, "超过 2 个"):
                    intake(make({f"{i}.per": SIMPLE for i in range(3)}))
        with patch.object(imports, "LIMIT", 10):
            for make in (folder, archive):
                with self.assertRaisesRegex(ValueError, "单个脚本超过"):
                    intake(make({"a.per": SIMPLE}))

    def test_unsafe_folder_names_and_malformed_requests(self):
        for rows in ([("d/../../a.per", SIMPLE)], [("d/a.per", SIMPLE), ("d/A.per", SIMPLE)],
                     [("d/a.per", SIMPLE), ("d/a.per", SIMPLE)], [("/etc/a.per", SIMPLE)], [("d/C:a.per", SIMPLE)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                intake(wire("folder", "d", rows))
        good = wire("file", "a.per", {"a.per": SIMPLE})
        self.assertEqual(list(intake(good).files), ["a.per"])
        for body in (b"", b"{}", b"{}\n", b"[]\n", good + b"x", good[:-1], b"\xff\n",
                     wire("other", "a", {"a.per": SIMPLE}), wire("file", "a", {}),
                     wire("file", "a", {"a.per": SIMPLE, "b.per": SIMPLE})):
            with self.subTest(body=body[:40]), self.assertRaises(ValueError):
                intake(body)

    def test_name_and_version_are_only_suggested(self):
        self.assertEqual(guess("Immortal v0.10f.zip"), ("Immortal", "0.10f"))
        self.assertEqual(guess("My_AI-2.1"), ("My AI", "2.1"))
        self.assertEqual(guess("Plain.per"), ("Plain", ""))


class Discover(unittest.TestCase):
    def find(self, files, *markers):
        return Discovery(files, frozenset(markers))

    def test_marker_and_load_graph_find_one_entry(self):
        found = intake(folder(DEMO))
        result = Discovery(found.files, found.markers)
        self.assertEqual((result.entry, result.others), ("ai/Demo.per", ["ai/Demo/econ.per"]))
        self.assertEqual(result.roots("ai/Demo.per"), dict(
            per_root="ai", per_roots=["ai", ""], xs_root="xs", xs_roots=["xs"], missing=[]))
        self.assertEqual(self.find(found.files).entry, "ai/Demo.per")

    def test_packaged_entry_and_per_tree_can_be_siblings(self):
        entry = "data/lobby/Main.per2"
        files = {entry: b'(load "Logic/start") (load "finish")',
                 "Ai/logic/START.per": b'(load "logic/step")', "Ai/logic/step.per": SIMPLE,
                 "ai/finish.per": b'(include "helper.xs")', "xs/helper.xs": b"",
                 "unrelated/start.per": SIMPLE}
        found = self.find(files, "data/lobby/main")
        root = found.roots(entry)
        self.assertEqual(found.entry, entry)
        self.assertEqual(root, dict(per_root="Ai", per_roots=["data/lobby", "data", "", "Ai"],
                                    xs_root="xs", xs_roots=["xs"], missing=[]))
        self.assertNotIn("unrelated", root["per_roots"])
        self.assertIn("unrelated/start.per", found.others)
        del files["unrelated/start.per"]
        self.assertEqual(self.find(files).entry, entry)

    def test_sibling_prefix_never_merges_trees_or_shadows_a_local_load(self):
        entry = "data/main.per2"
        files = {entry: b'(load "sub/start") (load "other")',
                 "one/sub/start.per": SIMPLE, "two/other.per": SIMPLE}
        self.assertEqual(self.find(files).roots(entry)["per_roots"], ["data", ""])
        files.update({"two/sub/start.per": SIMPLE, "one/other.per": SIMPLE})
        both = self.find(files)
        self.assertIsNone(both.entry)
        self.assertEqual(both.roots(entry)["per_root"], "data")
        self.assertEqual(set(both.roots(entry)["per_roots"]), {"data", "", "one", "two"})
        for root in ("one", "two"):
            self.assertEqual(both.roots(entry, root)["missing"], [])
        files["data/other.per"] = SIMPLE
        result = self.find(files).roots(entry)
        self.assertEqual(result["per_roots"], ["data", ""])
        self.assertEqual(result["missing"], ["sub/start.per"])

    def test_no_sibling_guess_for_unsafe_or_incomplete_loads(self):
        entry = "entry/main.per"
        files = {entry: b'(load "sub/start") (load "../other")',
                 "ai/sub/start.per": SIMPLE, "ai/other.per": SIMPLE}
        self.assertEqual(self.find(files).roots(entry)["per_roots"], ["entry", ""])
        files[entry] = b'(load "sub/start")'
        files["ai/sub/start.per"] = b'(load "missing")'
        result = self.find(files).roots(entry)
        self.assertEqual(result["per_root"], "entry")
        self.assertEqual(result["missing"], ["sub/start.per"])

    def test_a_cyclic_local_load_cannot_be_redirected_to_a_different_script(self):
        files = {"a.per": b'(load "a")', "other/a.per": SIMPLE}
        self.assertEqual(self.find(files).roots("a.per")["per_roots"], [""])

    def test_several_entries_are_left_to_the_user(self):
        result = self.find({"a.per": SIMPLE, "b.per": SIMPLE})
        self.assertEqual((result.entry, result.likely), (None, ["a.per", "b.per"]))
        self.assertEqual(self.find({"a.per": SIMPLE, "b.per": SIMPLE}, "b").entry, "b.per")
        loop = self.find({"a.per": b'(load "b")', "b.per": b'(load "a")'})
        self.assertEqual((loop.entry, loop.likely, loop.others), (None, [], ["a.per", "b.per"]))

    def test_comments_and_strings_are_not_dependencies(self):
        self.assertEqual(imports.references(ENTRY.decode()), [(False, "Demo/econ.per"), (True, "demo.xs")])
        self.assertEqual(imports.references('(load "../up")'), [(False, None)])

    def test_missing_and_ambiguous_dependencies(self):
        files = {"ai/a.per": b'(load "gone")(include "x.xs")', "one/x.xs": b"", "two/x.xs": b""}
        roots = self.find(files).roots("ai/a.per")
        self.assertEqual((roots["xs_root"], roots["xs_roots"], roots["missing"]),
                         (None, ["one", "two"], ["gone.per"]))
        self.assertEqual(self.find({**files, "xs/x.xs": b""}).roots("ai/a.per")["xs_root"], "xs")

    def test_every_fitting_xs_root_is_offered_and_only_ranked(self):
        roots = self.find(SPLIT).roots("ai/Split.per")
        self.assertEqual((roots["xs_root"], roots["xs_roots"], roots["missing"]), (None, ["other", "xs"], []))
        # One folder with everything the others have is still preselected, and the rest stay available.
        copy = {**SPLIT, "other/active.xs": b""}
        roots = self.find(copy).roots("ai/Split.per")
        self.assertEqual((roots["xs_root"], roots["xs_roots"]), ("other", ["other", "xs"]))
        # Letter case never splits one folder in two, and unrelated folders are not offered.
        mixed = {"a.per": SPLIT["ai/Split.per"], "XS/Active.xs": b"", "xs/sea.xs": b"", "docs/else.xs": b""}
        roots = self.find(mixed).roots("a.per")
        self.assertEqual((roots["xs_root"], roots["xs_roots"], roots["missing"]), ("XS", ["XS"], ["ships.xs"]))

    def test_xs_roots_cover_every_per_root(self):
        """The choice of another PER root must not hide the XS root it needs."""
        files = {"ai/a.per": b'(load "b")', "ai/b.per": SIMPLE, "b.per": b'(include "x.xs")', "lib/x.xs": b""}
        found = self.find(files)
        self.assertEqual(found.roots("ai/a.per")["per_root"], "ai")
        for root in ("ai", ""):
            self.assertEqual(found.roots("ai/a.per", root)["xs_roots"], ["lib"])

    def test_references_are_read_like_the_loader_reads_them(self):
        text = '(include ; "no.xs"\n "a.xs")(INCLUDE"b.xs")( ; x\n load\r\n"c")'
        self.assertEqual(imports.references(text), [(True, "a.xs"), (True, "b.xs"), (False, "c.per")])
        self.assertEqual(imports.references("(" + ";" * 200_000), [])


class Standin(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())
        self.base = Path(self.enterContext(TemporaryDirectory()))
        standin.write(self.base)
        self.pair = converted.load("match", self.base)
        self.library = Library(self.base, self.pair)

    def options(self, library, body, **changes):
        chosen = library.select(body)
        entry = changes.get("entry") or chosen["entry"]
        roots = library.roots(chosen["token"], entry)
        return dict(dict(token=chosen["token"], entry=entry, per_root=roots["per_root"], xs_root=roots["xs_root"],
                         civ="", require_civ=False, approximate=False, gather=False), **changes)

    def bring(self, body, label="Demo", version="1", library=None, replace=None, accept=False, **changes):
        """The user's whole path: select, check, register."""
        library = library or self.library
        options = self.options(library, body, **changes)
        report = library.check(options)
        return library.commit(dict(token=options["token"], check=report["id"], label=label, version=version,
                                   replace=replace, accept=accept))

    def tree(self):
        root = self.base / imports.FOLDER
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class Preflight(Standin):
    def report(self, files, **changes):
        return self.library.check(self.options(self.library, folder(files), **changes))

    def test_explicit_sibling_root_survives_validation_and_restart(self):
        files = {"data/lobby/start.per2": DEMO["ai/Demo.per"],
                 "ai/Demo/econ.per": DEMO["ai/Demo/econ.per"], "xs/demo.xs": DEMO["xs/demo.xs"]}
        body = folder(files)
        options = self.options(self.library, body, approximate=True, gather=True)
        self.assertEqual((options["entry"], options["per_root"], options["xs_root"]),
                         ("data/lobby/start.per2", "ai", "xs"))
        for root in ("../ai", "/ai", "ai/Demo", "xs", "else", None):
            with self.subTest(root=root), self.assertRaises(ValueError):
                self.library.check(dict(options, per_root=root))
        key = self.bring(body, "Sibling", "1", approximate=True, gather=True)
        scripts = Library(self.base, self.pair).scripts()
        self.assertEqual(scripts[key].per_root, "ai")
        scene = build(dict(mode="match", limit_s=6, seats=[dict(ai=key, difficulty="standard"), {}]),
                      self.pair, scripts=scripts)
        battle = Battle(scene)
        battle.advance(1)
        self.assertFalse(battle.error)
        self.assertEqual(scene.controllers[1].goals[7], 3)
        self.assertEqual(scene.controllers[1].xs_calls, 1)

    def test_registered_package_survives_restart_and_runs_in_a_match(self):
        body = folder(DEMO)
        key = self.bring(body, "Demo", "0.1b", approximate=True, gather=True)
        again = Library(self.base, self.pair)
        ai = again.scripts()[key]
        self.assertEqual((ai.label, ai.approximate, ai.gather), ("Demo 0.1b", True, True))
        row, = again.listing()["packages"]
        self.assertEqual((row["version"], row["digest"], row["error"]), ("0.1b", intake(body).digest, ""))
        scene = build(dict(mode="match", limit_s=6, seats=[dict(ai=key), {}]), self.pair, scripts=again.scripts())
        battle = Battle(scene)
        battle.advance(1)
        self.assertFalse(battle.error)
        self.assertEqual(scene.controllers[1].goals.get(7), 3)  # The XS dependency really ran.
        self.assertEqual(battle.latest[1]["verbs"]["train"], 1)

    def test_missing_active_dependency_and_bad_scripts_block(self):
        for name, files, expected in (
                ("load", {"a.per": b'(load "gone")\n' + SIMPLE}, "missing dependency gone.per"),
                ("include", {"a.per": b'(include "gone.xs")\n' + SIMPLE}, "missing dependency gone.xs"),
                ("escape", {"a.per": b'(load "../a")\n' + SIMPLE}, "unsafe dependency"),
                ("syntax", {"a.per": b"(defrule (true) =>"}, "unterminated"),
                ("xs", {"a.per": b'(include "a.xs")\n' + SIMPLE, "a.xs": b"void f( {"}, "a.xs"),
                ("opening scan", {"a.per": b"(defrule (true) => (no-such-action 1))"}, "no-such-action")):
            with self.subTest(name):
                report = self.report(files, entry="a.per")
                self.assertEqual(report["status"], "blocked")
                self.assertIn(expected, " ".join(r["message"] for r in report["levels"]))
                with self.assertRaisesRegex(ValueError, "未通过"):
                    self.library.commit(dict(token=self.library.stage.token, check=report["id"], label="x",
                                             version="", accept=True))
        self.assertFalse((self.base / imports.FOLDER).exists())

    def test_known_gaps_need_explicit_acceptance(self):
        files = {"a.per": b"#load-if-defined DIFFICULTY-HARD\n" + SIMPLE + b"""
(defrule (goal 1 5) => (no-such-action 1))
#end-if
#load-if-defined ISLANDS-MAP
(load "sea")
#end-if
"""}
        report = self.report(files)
        self.assertEqual((report["status"], report["missing"]), ("limited", ["sea.per"]))
        self.assertEqual({r["kind"]: r["status"] for r in report["levels"]}["hard"], "ok")
        self.assertEqual([r["status"] for r in report["levels"]].count("empty"), 5)
        self.assertEqual([g["operation"] for g in report["gaps"]], ["no-such-action"])
        request = dict(token=self.library.stage.token, check=report["id"], label="Gaps", version="")
        with self.assertRaisesRegex(ValueError, "请确认"):
            self.library.commit(request)
        self.library.commit(dict(request, accept=True))

    def test_the_user_can_choose_the_active_xs_root(self):
        right = self.report(SPLIT, xs_root="xs")
        self.assertEqual((right["status"], right["missing"]), ("limited", ["sea.xs", "ships.xs"]))
        self.assertEqual({r["status"] for r in right["levels"]}, {"ok"})
        self.assertEqual(len(right["levels"]), 6)
        request = dict(token=self.library.stage.token, check=right["id"], label="Split", version="")
        with self.assertRaisesRegex(ValueError, "请确认"):
            self.library.commit(request)
        key = self.library.commit(dict(request, accept=True))
        ai = Library(self.base, self.pair).scripts()[key]
        self.assertEqual(ai.xs_root, "xs")

        # The same loader as for a handwritten registry gives the same scripts from the same bytes.
        for name, data in SPLIT.items():
            path = self.base / "hand" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        file = self.base / "ai.json"
        file.write_text(json.dumps({"hand": dict(root="hand", entry="ai/Split.per", label="Hand",
                                                 per_root="ai", xs_root="xs")}))
        hand = registry(file, *converted.script_catalog(self.pair))["hand"]
        config = build(dict(mode="match", limit_s=60, seats=[{}, {}]), self.pair).configuration
        self.assertEqual({k: hand.load(config, 1, k).digest for k in imports.DIFFICULTIES},
                         {k: ai.load(config, 1, k).digest for k in imports.DIFFICULTIES})

        wrong = self.report(SPLIT, xs_root="other")
        self.assertEqual((wrong["status"], {r["status"] for r in wrong["levels"]}), ("blocked", {"error"}))
        self.assertIn("missing dependency other/active.xs", wrong["levels"][0]["message"])
        for unsafe in ("", "ai", "../xs", "/xs", "xs/", "xs/..", "no-such-folder", None, 1):
            with self.subTest(unsafe=unsafe), self.assertRaisesRegex(ValueError, "XS 根目录"):
                self.report(SPLIT, xs_root=unsafe)

    def test_every_choice_must_be_explicit(self):
        options = self.options(self.library, folder({"a.per": SIMPLE, "b.per": SIMPLE}), entry="a.per")
        # Exercise a catalog without any selectable civilization, independently
        # of the five complete documents now required at startup.
        catalog, _ = self.library.bridge()
        with (patch.object(self.library, "bridge", return_value=(catalog, ())),
              patch.object(imports, "preflight", side_effect=AssertionError("checked"))):
            for change in (dict(entry=None), dict(entry="c.per"), dict(approximate=None), dict(gather=None),
                           dict(require_civ=None), dict(civ=None), dict(civ="nobody"), dict(per_root="else"),
                           dict(xs_root=None), dict(require_civ=True), dict(token="old"), dict(extra=1)):
                with self.subTest(change), self.assertRaises(ValueError):
                    self.library.check({**options, **change})


class Storage(Standin):
    """File handling only, so the slow compatibility check is replaced here."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(imports, "preflight", return_value=OK))

    def test_duplicate_names_replacement_and_deletion(self):
        old = folder({"a.per": SIMPLE})
        new = folder({"a.per": SIMPLE * 2})
        key = self.bring(old)
        first = self.tree()
        with self.assertRaises(Conflict) as error:
            self.bring(new, "DEMO")
        self.assertEqual((error.exception.key, error.exception.label), (key, "Demo 1"))
        with self.assertRaises(Conflict) as error:
            self.bring(new, "内置 ai", "")
        self.assertIsNone(error.exception.key)
        with self.assertRaisesRegex(ValueError, "不存在"):
            self.bring(new, replace="pkg-0000000000")
        self.assertEqual(self.tree(), first)

        twin = self.bring(old, "Twin")
        self.assertEqual(self.bring(new, "Demo", "2", replace=key), key)
        packages = {k for k in self.tree() if k.startswith("packages/")}
        self.assertEqual(packages, {f"packages/{intake(b).digest}.zip" for b in (old, new)})  # Twin keeps old.
        self.library.remove(twin)
        self.assertEqual([k for k in self.tree() if k.startswith("packages/")],
                         [f"packages/{intake(new).digest}.zip"])
        self.assertEqual({k: s.label for k, s in Library(self.base, self.pair).scripts().items()}, {key: "Demo 2"})
        for unknown in ("pkg-0000000000", "../x", None):
            with self.assertRaisesRegex(ValueError, "只能删除"):
                self.library.remove(unknown)

    def test_failed_writes_change_nothing(self):
        key = self.bring(folder({"a.per": SIMPLE}))
        before, scripts = self.tree(), self.library.scripts()
        real = os.replace

        def fail(on):
            def replace(a, b):
                if Path(b).suffix == on:
                    raise OSError("disk full")
                real(a, b)
            return patch.object(imports.os, "replace", replace)

        for suffix in (".zip", ".json"):
            for target in (None, key):
                with self.subTest(suffix=suffix, target=target), fail(suffix), self.assertRaises(OSError):
                    self.bring(folder({"a.per": SIMPLE * 3}), "Other", replace=target)
                self.assertEqual(self.tree(), before)
        with fail(".json"), self.assertRaises(OSError):
            self.library.remove(key)
        self.assertEqual((self.tree(), self.library.scripts()), (before, scripts))
        self.bring(folder({"a.per": SIMPLE * 3}), "Other")  # Usable again afterwards.

    def test_cancelled_or_unchecked_selection_saves_nothing(self):
        options = self.options(self.library, folder({"a.per": SIMPLE}))
        request = dict(token=options["token"], label="x", version="")
        for check in (None, "guess"):
            with self.assertRaisesRegex(ValueError, "请先完成"):
                self.library.commit(dict(request, check=check))
        report = self.library.check(options)
        self.library.cancel(options["token"])
        with self.assertRaisesRegex(ValueError, "已失效"):
            self.library.commit(dict(request, check=report["id"]))
        self.assertFalse((self.base / imports.FOLDER).exists())

    def test_damage_is_reported_and_never_hidden_or_overwritten(self):
        key = self.bring(folder({"a.per": SIMPLE}))
        root = self.base / imports.FOLDER
        file = next((root / "packages").iterdir())
        good = file.read_bytes()
        file.write_bytes(good + b"x")
        damaged = Library(self.base, self.pair)
        self.assertEqual(damaged.scripts(), {})
        self.assertIn("digest mismatch", damaged.listing()["packages"][0]["error"])
        with self.assertRaisesRegex(ValueError, "控制器"):
            build(dict(mode="match", seats=[dict(ai=key), {}]), self.pair, scripts=damaged.scripts())
        self.bring(folder({"a.per": SIMPLE}), library=damaged, replace=key)  # Importing again repairs it.
        self.assertEqual(file.read_bytes(), good)

        list_file = root / "registry.json"
        for text in ("{", "[]", json.dumps(dict(schema=imports.SCHEMA, packages={"../x": {}}))):
            with self.subTest(text):
                list_file.write_text(text)
                broken = Library(self.base, self.pair)
                self.assertFalse(broken.listing()["enabled"])
                with self.assertRaisesRegex(ValueError, "原文件未改动"):
                    broken.select(folder({"a.per": SIMPLE}))
                self.assertEqual(list_file.read_text(), text)
        # A second Studio changed the list after this one read it.
        with self.assertRaisesRegex(ValueError, "其他程序修改"):
            self.library.remove(key)

    def test_registry_cannot_point_outside_its_folder(self):
        key = self.bring(folder({"a.per": SIMPLE}))
        file = self.base / imports.FOLDER / "registry.json"
        doc = json.loads(file.read_text(encoding="utf8"))
        for change in (dict(sha256="../../outside"), dict(root="/etc"), dict(approximate=1)):
            bad = {**doc, "packages": {key: {**doc["packages"][key], **change}}}
            file.write_text(json.dumps(bad), encoding="utf8")
            with self.subTest(change):
                self.assertIn("格式错误", Library(self.base, self.pair).error)

    @unittest.skipIf(os.name == "nt", "creating links needs a privilege on Windows")
    def test_links_in_the_storage_folder_are_not_followed(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "keep").write_text("mine")
        root = self.base / imports.FOLDER
        root.mkdir()
        (root / "packages").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.bring(folder({"a.per": SIMPLE}))
        self.assertEqual([p.name for p in outside.iterdir()], ["keep"])

    def test_handwritten_registry_is_kept_and_wins(self):
        (self.base / "p.per").write_bytes(SIMPLE)
        file = self.base / "ai.json"
        file.write_text(json.dumps({"mine": dict(root=".", entry="p.per", label="Mine")}))
        manual = registry(file, *converted.script_catalog(self.pair))
        library = Library(self.base, self.pair, manual)
        with self.assertRaises(Conflict) as error:
            self.bring(folder({"a.per": SIMPLE}), "mine", "", library=library)
        self.assertIsNone(error.exception.key)
        key = self.bring(folder({"a.per": SIMPLE}), library=library)
        self.assertEqual(library.scripts().keys(), {"mine", key})
        self.assertEqual([r["managed"] for r in library.listing()["packages"]], [False, True])
        with self.assertRaisesRegex(ValueError, "只能删除"):
            library.remove("mine")
        clash = Library(self.base, self.pair, {key: manual["mine"]})
        self.assertEqual(clash.scripts()[key].label, "Mine")
        self.assertIn("手写清单", clash.entries[key].error)

    def test_missing_or_wrong_conversion_data_refuses_imports(self):
        (self.base / "live-v1" / "lookup.json").unlink()
        library = Library(self.base, self.pair)
        self.assertIn("正式数据缺失", library.listing()["reason"])
        with self.assertRaisesRegex(ValueError, "对象索引"):
            library.select(folder({"a.per": SIMPLE}))


class Processes(Standin):
    """Two real processes on one data folder. Lines on their pipes are the barriers, never a sleep."""

    A, B, C = (folder({"a.per": SIMPLE * n}) for n in (1, 2, 3))

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(imports, "preflight", return_value=OK))

    @contextmanager
    def studio(self, action, *options):
        action = {k: v.hex() if isinstance(v, bytes) else v for k, v in action.items()}
        process = subprocess.Popen(
            [sys.executable, "-B", "-m", "sim.tests.studio_imports_worker", str(self.base), json.dumps(action),
             *options], env=environment(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            encoding="utf8")
        try:
            yield process
        finally:
            process.kill()
            process.communicate()

    def hear(self, process, expected):
        line = process.stdout.readline().strip()
        self.assertEqual(line.split(" ")[0], expected, line)
        return line.partition(" ")[2]

    def tell(self, process):
        process.stdin.write("\n")
        process.stdin.flush()

    def check(self, titles):
        """What a restart sees. Every entry works, and exactly its packages are on disk."""
        again = Library(self.base, self.pair)
        self.assertEqual((again.error, [e.error for e in again.entries.values() if e.error]), ("", []))
        self.assertEqual(sorted(e.title for e in again.entries.values()), sorted(titles))
        self.assertEqual({k for k in self.tree() if k.startswith("packages/")},
                         {f"packages/{e.data['sha256']}.zip" for e in again.entries.values()})
        self.assertFalse([k for k in self.tree() if k.endswith(".tmp")])
        self.assertEqual(self.tree().get(".lock", b""), b"")
        return again

    def test_two_writers_never_both_succeed_and_lose_one(self):
        """The first is held right after its consistency check, where the second used to pass it too."""
        for name in ("register", "replace", "remove", "remove and replace"):
            with self.subTest(name):
                for key in list(Library(self.base, self.pair).entries):
                    Library(self.base, self.pair).remove(key)
                library = Library(self.base, self.pair)
                one = self.bring(self.A, "One", "", library=library)
                two = self.bring(self.B, "Two", "", library=library)
                add = dict(body=self.C, label="New")
                first, second, titles = {
                    "register": (add, dict(body=folder({"a.per": SIMPLE * 4}), label="Late"), ["One", "Two", "New"]),
                    "replace": (dict(add, replace=one), dict(add, label="Late", replace=two), ["New", "Two"]),
                    "remove": (dict(remove=one), dict(remove=two), ["Two"]),
                    "remove and replace": (dict(remove=one), dict(add, replace=one), ["Two"])}[name]
                with self.studio(first, "--pause", "checked") as a, self.studio(second) as b:
                    self.hear(a, "ready"), self.hear(b, "ready")
                    self.tell(a)
                    self.hear(a, "paused")
                    self.tell(b)
                    self.hear(b, "waiting")  # It cannot pass the check while the first is inside.
                    self.tell(a)
                    self.hear(a, "ok")
                    self.assertIn("请重启 Studio", self.hear(b, "refused"))
                self.check(titles)

    def test_after_a_restart_the_second_writer_succeeds(self):
        with self.studio(dict(body=self.A, label="One")) as a, self.studio(dict(body=self.B, label="Two")) as b:
            self.hear(a, "ready"), self.hear(b, "ready")
            self.tell(a)
            self.hear(a, "ok")
            self.tell(b)
            self.hear(b, "refused")
        self.check(["One"])
        with self.studio(dict(body=self.B, label="Two")) as b:
            self.hear(b, "ready")
            self.tell(b)
            self.hear(b, "ok")
        self.check(["One", "Two"])

    def test_a_killed_process_leaves_no_lock_and_no_half_change(self):
        for point, changed in (("checked", False), ("stored", False), ("unsaved", False), ("saved", True)):
            for name in ("register", "replace", "remove"):
                if name == "remove" and point == "stored":
                    continue
                with self.subTest(point=point, change=name):
                    for key in list(Library(self.base, self.pair).entries):
                        Library(self.base, self.pair).remove(key)
                    one = self.bring(self.A, "One", "", library=Library(self.base, self.pair))
                    action = {"register": dict(body=self.B, label="New"), "remove": dict(remove=one),
                              "replace": dict(body=self.B, label="New", replace=one)}[name]
                    with self.studio(action, "--die", point) as dead:
                        self.hear(dead, "ready")
                        self.tell(dead)
                        self.assertEqual((dead.stdout.readline(), dead.wait(30)), ("", 9))
                    after = {"register": ["One", "New"], "replace": ["New"], "remove": []}[name]
                    titles = after if changed else ["One"]
                    # The saved state is complete at once. The next change also finishes the cleanup.
                    again = Library(self.base, self.pair)
                    self.assertEqual(sorted(e.title for e in again.entries.values() if e.ai), sorted(titles))
                    self.bring(self.C, "Next", "", library=again)
                    self.check([*titles, "Next"])

    def test_unfinished_files_are_removed_and_unknown_ones_kept(self):
        key = self.bring(self.A)
        root = self.base / imports.FOLDER
        mine = [root / "packages" / name for name in ("0" * 64 + ".zip", "notes.tmp")]
        half = [root / f".{'a' * 32}.tmp", root / "packages" / f".{'b' * 32}.tmp"]
        for path in (*mine, *half):
            path.write_bytes(b"x")
        self.library.remove(key)
        self.assertEqual([p.exists() for p in (*mine, *half)], [True, True, False, False])

    def test_a_busy_folder_is_refused_and_changes_nothing(self):
        key = self.bring(self.A)
        before = self.tree()
        with patch.object(imports, "WAIT", 0.1), imports._locked(self.base / imports.FOLDER / ".lock"):
            for change in (lambda: self.bring(self.B, "Other"), lambda: self.library.remove(key)):
                with self.assertRaisesRegex(ValueError, "另一个 Studio 正在修改"):
                    change()
        self.assertEqual(self.tree(), before)
        self.library.remove(key)

    def test_threads_of_one_process_exclude_each_other_too(self):
        path, inside, most = self.base / "lock", [], []

        def work():
            for _ in range(20):
                with imports._locked(path):
                    inside.append(1)
                    most.append(len(inside))
                    inside.pop()
        threads = [Thread(target=work) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual((len(most), max(most)), (80, 1))

    @unittest.skipIf(os.name == "nt", "the real calls are used there")
    def test_windows_calls_follow_their_contract(self):
        """msvcrt locks bytes from the current position and reports a held one as PermissionError."""
        held = {}

        class Fake:
            LK_NBLCK, LK_UNLCK = 2, 0

            @staticmethod
            def locking(fd, mode, count):
                info = os.fstat(fd)
                spot = info.st_ino, os.lseek(fd, 0, os.SEEK_CUR), count
                if mode == Fake.LK_UNLCK:
                    if held.pop(spot) != fd:
                        raise OSError("not the owner")
                elif spot in held:
                    raise PermissionError(13, "Permission denied")
                else:
                    held[spot] = fd

        with patch.object(imports, "fcntl", None), patch.object(imports, "msvcrt", Fake, create=True):
            key = self.bring(self.A)
            self.assertEqual(held, {})
            with imports._locked(self.base / imports.FOLDER / ".lock"), patch.object(imports, "WAIT", 0):
                with self.assertRaisesRegex(ValueError, "另一个 Studio 正在修改"):
                    self.library.remove(key)
            self.library.remove(key)
            self.assertEqual(held, {})
        self.check([])

    def test_a_target_that_is_briefly_open_elsewhere_is_retried(self):
        real, calls = os.replace, []

        def replace(a, b):
            calls.append(b)
            if len(calls) < 3:
                raise PermissionError(13, "in use")
            real(a, b)
        with patch.object(imports.os, "replace", replace), patch.object(imports, "sleep"):
            self.bring(self.A)
        self.check(["Demo 1"])

    def test_reading_during_a_change_ends_with_one_consistent_state(self):
        key = self.bring(self.A, "One", "")
        real, once = Library._load, []

        def load(library, data):
            if not once:  # Another Studio replaces the package between the list and the file.
                once.append(1)
                self.bring(self.B, "Two", "", replace=key)
            return real(library, data)
        with patch.object(Library, "_load", load):
            again = Library(self.base, self.pair)
        self.assertEqual([(e.title, e.error) for e in again.entries.values()], [("Two", "")])


@unittest.skipUnless(EXTRA, "Studio requires aiohttp")
class Service(unittest.IsolatedAsyncioTestCase):
    async def test_import_through_http_restart_and_removal(self):
        from aiohttp import ClientSession
        module = "sim.tests.studio_standin"
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            standin.write(d)
            (d / "p.per").write_bytes(SIMPLE)
            (d / "ai.json").write_text(json.dumps({"mine": dict(root=".", entry="p.per", label="Mine")}))
            manual = ("--ai-config", str(d / "ai.json"))

            async def post(name, body, status=200, origin=None):
                kind = dict(data=body) if isinstance(body, bytes) else dict(json=body)
                async with http.post(f"{url}/api/ai/{name}", headers={"Origin": origin or url}, **kind) as r:
                    self.assertEqual(r.status, status, await r.text())
                    return await r.json() if r.content_type == "application/json" else None

            async def kinds():
                async with http.get(url + "/api/catalog") as r:
                    data = await r.json()
                self.assertEqual(data["match"]["scripts"], data["arena"]["scripts"])
                return {s["kind"]: s["label"] for s in data["match"]["scripts"]}

            async with (server(d, d, module=module, scripts=manual) as url, ClientSession() as http,
                        asyncio.timeout(60)):
                self.assertEqual(await kinds(), {"mine": "Mine"})
                await post("select", archive(DEMO), 403, "https://example.invalid")
                await post("select", b"[]\n", 400)
                chosen = await post("select", archive(DEMO))
                roots = chosen["roots"][chosen["entry"]]
                report = await post("check", dict(
                    token=chosen["token"], entry=chosen["entry"], per_root=roots["per_root"],
                    xs_root=roots["xs_root"], civ="cavalry", require_civ=False, approximate=False, gather=False))
                self.assertEqual((report["status"], report["civ"]), ("ok", "cavalry"))
                request = dict(token=chosen["token"], check=report["id"], label="mine", version="")
                clash = await post("commit", request, 409)
                self.assertEqual(clash["conflict"], dict(key=None, label="Mine"))
                key = (await post("commit", dict(request, label="Demo", version="0.1b")))["key"]
                self.assertEqual(await kinds(), {"mine": "Mine", key: "Demo 0.1b"})
                async with http.ws_connect(url + "/control", origin=url) as ws:
                    await ws.receive_json()
                    form = dict(mode="match", limit_s=4, seats=[dict(ai=key, civ="cavalry"), {}])
                    await ws.send_json(dict(id=1, op="load", config=form))
                    state = await ws.receive_json()
                    self.assertEqual(state["meta"]["scripts"]["1"]["label"], "Demo 0.1b")
                    refused = await post("remove", dict(key=key), 400)
                    self.assertIn("正在演练", refused["message"])

            async with server(d, d, module=module) as url, ClientSession() as http:  # --builtin-only
                self.assertEqual(await kinds(), {})
                async with http.get(url + "/api/ai") as r:
                    self.assertFalse((await r.json())["enabled"])
                await post("select", archive(DEMO), 400)

            async with (server(d, d, module=module, scripts=("--port", "0")) as url,
                        ClientSession() as http, asyncio.timeout(60)):
                self.assertEqual(await kinds(), {key: "Demo 0.1b"})
                await post("remove", dict(key=key))
                self.assertEqual(await kinds(), {})

    async def test_two_services_on_one_data_folder(self):
        """Both pages finish their check, then register, replace and remove at the same time."""
        from aiohttp import ClientSession
        module = "sim.tests.studio_standin"
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            standin.write(d)

            async def post(http, url, name, body):
                kind = dict(data=body) if isinstance(body, bytes) else dict(json=body)
                async with http.post(f"{url}/api/ai/{name}", headers={"Origin": url}, **kind) as r:
                    return r.status, await r.json()

            async def prepare(http, url, label, replace, files, xs_root):
                status, chosen = await post(http, url, "select", folder(files))
                self.assertEqual(status, 200, chosen)
                roots = chosen["roots"][chosen["entry"]]
                status, report = await post(http, url, "check", dict(
                    token=chosen["token"], entry=chosen["entry"], per_root=roots["per_root"],
                    xs_root=xs_root, civ="", require_civ=False, approximate=False, gather=False))
                self.assertEqual((status, report["status"]), (200, "limited"))
                return "commit", dict(token=chosen["token"], check=report["id"], label=label, version="",
                                      replace=replace, accept=True)

            async def race(*actions):
                """Start two services, let actions prepare on each, then send both changes at once."""
                async with (server(d, d, module=module, scripts=("--port", "0")) as one,
                            server(d, d, module=module, scripts=("--port", "0")) as two,
                            ClientSession() as http, asyncio.timeout(90)):
                    ready = []
                    for url, action in zip((one, two), actions):
                        ready.append((url, *(await prepare(http, url, *action) if isinstance(action, tuple)
                                             else ("remove", dict(key=action)))))
                    done = await asyncio.gather(*(post(http, *r) for r in ready))
                    self.assertEqual(sorted(s for s, _ in done), [200, 400], done)
                    self.assertIn("请重启 Studio", next(b["message"] for s, b in done if s == 400))
                    return next(i for i, (s, _) in enumerate(done) if s == 200)

            async def saved():
                async with (server(d, d, module=module, scripts=("--port", "0")) as url, ClientSession() as http,
                            http.get(url + "/api/ai") as r):
                    rows = (await r.json())["packages"]
                self.assertEqual([p["error"] for p in rows if p["error"]], [])
                self.assertEqual({p.stem for p in (d / imports.FOLDER / "packages").iterdir()},
                                 {p["digest"] for p in rows})
                return {p["label"]: p["key"] for p in rows}

            def variant(n):
                return {**SPLIT, "ai/Split.per": SPLIT["ai/Split.per"] + b"; %d\n" % n}

            won = await race(("One", None, variant(1), "xs"), ("Two", None, variant(2), "xs"))
            rows = await saved()
            self.assertEqual(list(rows), [("One", "Two")[won]])
            key = next(iter(rows.values()))
            won = await race(("Three", key, variant(3), "xs"), key)
            self.assertEqual(await saved(), {} if won else {"Three": key})


if __name__ == "__main__":
    unittest.main()
