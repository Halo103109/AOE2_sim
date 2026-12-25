"""Import external PER+XS packages in Studio. Self-written scripts and public stand-in data only.

A pass says nothing about a real third-party package or about Build 188329.
"""
from __future__ import annotations

import asyncio
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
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
from sim.tests.test_studio_parity import EXTRA, server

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

    def test_every_choice_must_be_explicit(self):
        options = self.options(self.library, folder({"a.per": SIMPLE, "b.per": SIMPLE}), entry="a.per")
        with patch.object(imports, "preflight", side_effect=AssertionError("checked")):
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


if __name__ == "__main__":
    unittest.main()
