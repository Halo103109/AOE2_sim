"""Only authored fixtures. No local game or network required."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from sim.per.host_loader import load
from sim.per.language import ScriptError
from sim.per.sources import Archive, Directory, MappingSource


RULE = b"(defrule (not (false)) => (set-goal test 7))"
FILES = {
    "drs/Start.per2": b"""\xef\xbb\xbf; main
#load-if-defined Difficulty-Extreme
(defconst test alias)
#load-if-not-defined skip
(load "sub\\More")
#else
(load "missing")
#end-if
#else
(defrule (true) => (do-nothing))
#end-if
""",
    "aI/Sub/more.per": b"""(defconst alias 40)
(defconst alias 41)
(include "ping")
(include "PING.xs")
#load-if-defined test
""" + RULE + b"""
#end-if
(defrule (future 3) => (chat-to-all "A;B (c)")) ; comment""",
    "xs/Ping.xs": b"void ping() {}",
}


def read(source, *macros):
    return load(source, "drs/start.per2", per_root="AI", xs_root="XS", defines=macros)


class PackageTests(TestCase):
    def test_active_closure_and_provenance(self):
        program = read(MappingSource(FILES), "difficulty-extreme")
        self.assertEqual(program.resolve("test"), "41")
        self.assertEqual(program.replacements, ("alias",))
        self.assertEqual(str(program.rules[0].location), "aI/Sub/more.per:6")
        self.assertEqual(program.rules[1].actions[0][1], '"A;B (c)"')
        self.assertEqual(program.summary()["operations"]["fact:future"], 1)
        self.assertEqual(set(program.files), set(FILES))
        self.assertEqual(tuple(program.includes), ("xs/Ping.xs",))
        self.assertIs(deepcopy(program), program)
        with self.assertRaises(TypeError):
            program.symbols["test"] = 4

    def test_inactive_dependencies_are_not_read(self):
        source = MappingSource({"drs/Start.per2": FILES["drs/Start.per2"]})
        p = read(source)
        self.assertEqual(len(p.rules), 1)
        self.assertNotEqual(p.digest, read(source, "another").digest)
        with self.assertRaisesRegex(ScriptError, r"Start.per2:5: missing dependency"):
            read(source, "difficulty-extreme")

    def test_archive_directory_and_memory_identical(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(root / "data.zip", "w") as folder:
                for name, data in FILES.items():
                    folder.writestr(name, data)
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            package = root / "data.zip"
            with self.assertRaisesRegex(ScriptError, "digest"):
                Archive(package, sha256="0"*64)
            z = Archive(package, sha256=sha256(package.read_bytes()).hexdigest())
            packages = [read(s, "DIFFICULTY-EXTREME").summary()
                        for s in (z, Directory(root), MappingSource(FILES))]
            self.assertEqual(packages[0], packages[1])
            self.assertEqual(packages[1], packages[2])

    def test_reject_unscoped_or_duplicate_keys(self):
        for key in ("../a", "/a", "a/./b", "a\\b", "a.", "a ", "D:/a", "a//b"):
            with self.subTest(key=key), self.assertRaises(ScriptError):
                MappingSource({key: RULE})
        with self.assertRaises(ScriptError):
            MappingSource({"A": RULE, "a": RULE})
        for kw in (dict(per_root="../root"), dict(xs_root="/global"),
                   dict(defines=["not a symbol"]), dict(defines="alone")):
            with self.subTest(kw=kw), self.assertRaises(ScriptError):
                load(MappingSource({"a": RULE}), "a", **kw)

    def test_malformed_sources_do_not_partially_load(self):
        for tail in (b"\xff", b'(load "a")', b'(load "../outside")', b'(include "d:bad")',
                     b'#load-if-defined x\n#else\n#else\n#end-if', b"((()))",
                     b'#end-if', b'(#bad)', b'(defrule (or (true)) => (do-nothing))',
                     b'(defrule (true) => (x "unterminated))', b"(defrule (true) => )"):
            with self.subTest(tail=tail), self.assertRaises(ScriptError):
                load(MappingSource({"a.per": RULE+b"\n"+tail}), "a.per")

    def test_rule_limit_is_applied_after_expansion(self):
        with self.assertRaisesRegex(ScriptError, "rule limit"):
            load(MappingSource({"a": b'(load "b")'+RULE, "b.per": (RULE+b"\n")*10000}), "a")
