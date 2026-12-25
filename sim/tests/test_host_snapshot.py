"""Continue, fork, restore and restart one synthetic PER/XS match, step by step.

host_restart is the reference: it executes the whole prefix again. A snapshot
must reach the same views, commands, receipts and digests without executing
any of it, here and in a new interpreter with another string hash seed.

Run this module directly to time both formats for a growing prefix:
    python -m sim.tests.test_host_snapshot
"""
from collections import Counter, deque
from copy import deepcopy
from dataclasses import asdict
import errno
from fractions import Fraction
import json
import os
from pathlib import Path
from random import Random
import subprocess
import stat
from types import MappingProxyType
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest import TestCase, skipUnless
from unittest.mock import patch

from sim import startup, wildlife
from sim.match import Match, openings
from sim.model import Order, Unit
from sim.per import host_restart, host_snapshot
from sim.per.host_match import Package, Schedule, ScriptMatch, _Policy
from sim.per.host_vm import Machine
from sim.per.sources import MappingSource
from sim.session import Limits, ReplayError, Session, codec, graph
from sim.systems import SYSTEMS
from sim.tests import test_host_process_restart as restart
from sim.world import World

ROOT = Path(__file__).resolve().parents[2]
SPLIT, END = 15, 75
PER = restart.PER.replace(b"(goal 51 1)", b"(or (goal 51 1) (goal 51 2))") + b"""
(defrule (true) => (up-full-reset-search) (up-find-local c: 4 c: 9)
  (up-find-remote c: 4 c: 1) (up-get-search-state 70))
(defrule (up-compare-goal 70 c:> 0) (up-compare-goal 72 c:> 0) =>
  (up-target-objects 0 action-default -1 -1))
"""


def make(seed=3, per=PER, **options):
    """Two scripted seats. Their archers start in range of each other."""
    package = Package(MappingSource({"self.per": per, "seat.xs": restart.XS}), "self.per")
    book = openings()
    book["start"] = [*book["start"], ["archer", 10, 0], ["archer", 10, 2], ["house", -5, -5], ["house", -5, 6]]
    book["systems"] = {"construction": {}, "harvest": {}, "projectiles": {}, "posture": {}, "endgame": {}}
    return ScriptMatch(Match(spacing=25, limit_s=2000, stock=(500, 500, 200, 200)), {1: package, 2: package},
                       book=book, seed=seed, schedules={1: Schedule(every=2, auto_gather=True),
                                                        2: Schedule(every=3, auto_gather=True)}, **options)


def evidence(match):
    """What each seat sees, sent and got back, plus every machine and the world."""
    game = match._game
    return dict(
        turn=codec.digest(asdict(match.turn)), world=game._world.checksum(), session=game.checksum,
        frames={str(k): codec.digest(asdict(match.frame(k))) for k in game.seats},
        machines={str(k): host_restart.machine_digest(match._policy(k).ai) for k in match._scripts})


def follow(match, until):
    rows = [evidence(match)]
    while match.turn.tick < until:
        match.step(ticks=min(match.interval, until-match.turn.tick))
        rows.append(evidence(match))
    return rows


class Calls:
    """Count every way to execute history while a match is being loaded."""
    targets = ((Machine, "scan"), (_Policy, "__call__"), (World, "advance"), (World, "step"),
               (World, "issue"), (Session, "step"), (ScriptMatch, "step"))

    def __enter__(self):
        self.counts = Counter({f"{cls.__name__}.{name}": 0 for cls, name in self.targets})
        self.patches = [patch.object(cls, name, self.wrap(cls, name)) for cls, name in self.targets]
        for item in self.patches:
            item.start()
        return self.counts

    def __exit__(self, *_):
        for item in self.patches:
            item.stop()

    def wrap(self, cls, name):
        original = getattr(cls, name)

        def call(*args, **kwargs):
            self.counts[f"{cls.__name__}.{name}"] += 1
            return original(*args, **kwargs)
        return call


def child(path, expected):
    """Entry point of the new interpreter. Writes one JSON line."""
    template = make()
    with Calls() as calls:
        match = host_snapshot.load(template, path, expected=expected)
    print(json.dumps(dict(pid=os.getpid(), probe=hash("aoe2-sim"), calls=calls, rows=follow(match, END),
                          report=codec.digest(match.report()), split=expected,
                          replay=codec.digest(host_restart.payload(match)))))


def signed(body):
    return codec.encode({"payload": body, "sha256": codec.digest(body)})


class SnapshotTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = make()
        cls.match = cls.template.fork()
        cls.match.run(SPLIT)
        cls.raw = host_snapshot.dumps(cls.match)

    def body(self):
        return json.loads(self.raw)["payload"]

    def refuse(self, raw, reason, *, template=None, **options):
        template = template or self.template
        before = evidence(template)
        with self.assertRaisesRegex(ReplayError, reason):
            host_snapshot.loads(template, raw, **options)
        self.assertEqual(template.turn.index, 0)
        self.assertEqual(evidence(template), before)

    def test_the_split_has_every_kind_of_live_state(self):
        world = self.match._game._world
        self.assertTrue(world.shots, "a projectile is in flight")
        self.assertTrue(any(u.queue for u in world.units.values()), "a unit is in production")
        self.assertTrue(any(u.order.verb == "gather" for u in world.units.values()))
        for seat in (1, 2):
            state = self.match._policy(seat).ai.state
            self.assertTrue(state.timers and state.xs.arrays and state.xs.values and state.goals)
            self.assertNotEqual(state.random.getstate(), Random(3).getstate())
            self.assertTrue(self.match.report()["scripts"][str(seat)]["accepted"])

    def test_all_branches_agree_after_every_step(self):
        continued = self.match.fork()
        branches = dict(fork=self.match.fork(), snapshot=host_snapshot.loads(self.template, self.raw),
                        restart=host_restart.loads(self.template, host_restart.dumps(self.match)))
        expected = follow(continued, END)
        for part in ("turn", "world", "session", "frames", "machines"):
            self.assertNotEqual(expected[0][part], expected[-1][part], part)
        for seat in (1, 2):
            report = continued.report()["scripts"][str(seat)]
            self.assertTrue(any(k.startswith("trained/") for k in report["completed"]))
        for name, branch in branches.items():
            with self.subTest(branch=name):
                rows = follow(branch, END)
                self.assertEqual(len(rows), len(expected))
                for index, (actual, row) in enumerate(zip(rows, expected)):
                    self.assertEqual(actual, row, f"step {index}")
                self.assertEqual(branch.report(), continued.report())
                self.assertEqual(host_restart.dumps(branch), host_restart.dumps(continued))
                self.assertEqual(host_snapshot.dumps(branch), host_snapshot.dumps(continued))
        # No branch moved the state that all of them came from.
        self.assertEqual(host_snapshot.dumps(self.match), self.raw)

    def test_new_processes_agree_after_every_step(self):
        expected, probes = follow(self.match.fork(), END), {hash("aoe2-sim")}
        final = self.match.fork()
        final.run(END)
        seeds = [s for s in ("1", "2", "3") if s != os.environ.get("PYTHONHASHSEED")][:2]
        code = "import sys; from sim.tests.test_host_snapshot import child; child(*sys.argv[1:])"
        with TemporaryDirectory() as folder, _Processes() as processes:
            path = Path(folder) / "match.json"
            signature = host_snapshot.save(self.match, path)
            self.assertEqual(path.read_bytes(), self.raw)
            for seed in seeds:
                env = {k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ}
                processes.append(subprocess.Popen(
                    [sys.executable, "-B", "-S", "-c", code, str(path), signature], cwd=ROOT, text=True,
                    env=env | {"PYTHONHASHSEED": seed}, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
            for seed, process in zip(seeds, processes):
                out, err = process.communicate(timeout=300)
                self.assertEqual(process.returncode, 0, err)
                result = json.loads(out)
                with self.subTest(hash_seed=seed):
                    self.assertNotEqual(result["pid"], os.getpid())
                    self.assertEqual(set(result["calls"].values()), {0})
                    self.assertEqual(result["rows"], expected)
                    self.assertEqual(result["report"], codec.digest(final.report()))
                    self.assertEqual(result["replay"], codec.digest(host_restart.payload(final)))
                probes.add(result["probe"])
        self.assertEqual(len(probes), 3, "the processes must hash strings differently")

    def test_restoring_executes_no_history(self):
        with Calls() as calls:
            restored = host_snapshot.loads(self.template, self.raw)
        self.assertEqual(set(calls.values()), {0}, calls)
        self.assertEqual(evidence(restored), evidence(self.match))
        # The same counters do see the replaying format.
        document = host_restart.dumps(self.match)
        with Calls() as calls:
            host_restart.loads(self.template, document)
        self.assertEqual(calls["Machine.scan"], sum(self.match._policy(k).scans for k in (1, 2)))
        self.assertEqual(calls["ScriptMatch.step"], self.match.turn.index)

    def test_restored_matches_are_independent(self):
        first, second = (host_snapshot.loads(self.template, self.raw) for _ in range(2))
        follow(first, END)
        self.assertEqual(evidence(second), evidence(self.match))
        self.assertEqual(self.template.turn.index, 0)
        self.assertEqual(host_snapshot.dumps(second), self.raw)
        first._policy(1).ai.catalog.constants.clear()
        self.assertTrue(second._policy(1).ai.catalog.constants)
        self.assertTrue(self.template._policy(1).ai.catalog.constants)

    def test_manual_seats_and_rejections_continue(self):
        root = restart.make()
        match = root.fork()
        restart.advance(match, 7)
        copy = host_snapshot.loads(root, host_snapshot.dumps(match))
        self.assertEqual(copy.required, (3,))
        for m in (match, copy):
            restart.advance(m, 31)
        self.assertTrue(any(reason for f in match._game._log for _, _, reason in f["receipts"]))
        self.assertEqual(restart.evidence(copy), restart.evidence(match))

    def test_optional_systems_and_native_controllers(self):
        """Fortifications need custom gate rules, so its plain state is not covered here."""
        settings = {k: {} for k in SYSTEMS if k not in ("fortifications", "wildlife")}
        settings.update(volley={"weapons": {}}, livestock={"speed": 1, "capture_radius": 4},
                        incoming={"threats": "damage", "reactions": True}, auras={"effects": []},
                        bursts={"schema": "sim.bursts.v1", "weapons": {}})
        package = Package(MappingSource({"self.per": b"(defrule (true) => (train villager))"}), "self.per")
        for terrain, systems in (("open", settings), ("islands", {}), ("coast", {}), ("open", "wildlife")):
            with self.subTest(terrain=terrain, systems=bool(systems)):
                # Animals of several species take the place of ``livestock``, with settings of their own.
                book = (wildlife.opening(openings() | {"systems": {"harvest": {}}}) if systems == "wildlife"
                        else openings() | {"systems": systems})
                root = ScriptMatch(Match(terrain=terrain), {1: package}, idle=(2,), book=book,
                                   schedule=Schedule(auto_gather=True, allow_approximate=True))
                match = root.fork()
                match.run(31)
                raw = host_snapshot.dumps(match)
                copy = host_snapshot.loads(root, raw)
                self.assertEqual(host_snapshot.dumps(copy), raw)
                self.assertEqual(follow(copy, 41), follow(match, 41))

    def test_start_and_end_of_a_match(self):
        root = make()
        copy = host_snapshot.loads(root, host_snapshot.dumps(root))
        self.assertEqual(follow(copy, 6), follow(root.fork(), 6))
        ended = Package(MappingSource({"self.per": b"(defrule (game-time > 2) => (resign))"}), "self.per")
        root = ScriptMatch(Match(), {1: ended}, idle=(2,), book=openings() | {"systems": {"endgame": {}}})
        match = root.fork()
        match.run(20)
        self.assertEqual(match.turn.status, "win")
        copy = host_snapshot.loads(root, host_snapshot.dumps(match))
        self.assertTrue(copy.done)
        self.assertEqual(copy.report(), match.report())

    def test_other_inputs_are_refused_before_the_state_is_read(self):
        edited = make()
        edited._policy(1).ai.catalog.constants["villager-class"] = 1
        cases = {"seed": make(seed=4), "script": make(per=PER+b"(defrule (false) => (do-nothing))"),
                 "side": make(reverse=True), "catalog": edited}
        for name, template in cases.items():
            with self.subTest(input=name), patch.object(graph, "load") as read:
                self.refuse(self.raw, "header: snapshot does not match", template=template)
                read.assert_not_called()

    def test_versions_and_digests_are_refused_before_the_state_is_read(self):
        later, engine = self.body(), self.body()
        later["schema"] = "sim.per.snapshot.v2"
        engine["engine"] = "0"*64
        altered = json.loads(self.raw)
        altered["payload"]["session"] = "0"*64
        cases = ((signed(later), "header: unsupported snapshot version", {}),
                 (host_restart.dumps(self.match), "header: unsupported snapshot version", {}),
                 (signed(engine), "header: snapshot was written by another simulator version", {}),
                 (codec.encode(altered), "header: snapshot digest mismatch", {}),
                 (self.raw, "header: unexpected snapshot digest", dict(expected="0"*64)))
        for raw, reason, options in cases:
            with self.subTest(reason=reason), patch.object(graph, "load") as read:
                self.refuse(raw, reason, **options)
                read.assert_not_called()
        with self.assertRaises(ReplayError):
            host_restart.loads(self.template, self.raw)
        with self.assertRaisesRegex(ValueError, "fresh"):
            host_snapshot.loads(self.match, self.raw)

    def test_unidentified_or_changed_sources_are_refused(self):
        self.assertEqual(startup.installed(), startup.ENGINE)
        with patch.object(startup, "files", side_effect=OSError("unreadable")):
            self.assertIsNone(startup.installed())
        for started, installed, reason in (("0"*64, startup.ENGINE, "sources changed"),
                                           (startup.ENGINE, None, "sources changed"),
                                           (None, None, "could not be identified")):
            with self.subTest(reason=reason, installed=installed), patch.object(startup, "ENGINE", started), \
                    patch.object(startup, "installed", return_value=installed), TemporaryDirectory() as folder:
                self.refuse(self.raw, reason)
                with self.assertRaisesRegex(ReplayError, reason):
                    host_snapshot.save(self.match, Path(folder) / "match.json")
                self.assertEqual(os.listdir(folder), [])

    def test_limits_come_from_the_template(self):
        """Budgets are local. They are not part of the input identity."""
        small = make(limits=Limits(ticks=40))
        for name, copy in (("snapshot", host_snapshot.loads(small, self.raw)),
                           ("restart", host_restart.loads(small, host_restart.dumps(self.match)))):
            with self.subTest(format=name):
                self.assertEqual(evidence(copy), evidence(self.match))
                with self.assertRaisesRegex(ValueError, "tick budget exceeded"):
                    copy.run(END)
                expected = self.match.fork()
                self.assertEqual(follow(copy, 40), follow(expected, 40))
                before = evidence(copy)
                with self.assertRaisesRegex(ReplayError, "step budget exceeded"):
                    copy.step()
                self.assertEqual(evidence(copy), before)
                expected.run(END)
        self.refuse(self.raw, "exceeds the session budget", template=make(limits=Limits(ticks=SPLIT-1)))

    def test_truncated_snapshots_are_refused(self):
        size = len(self.raw)
        with patch.object(graph, "load") as read:
            # The final byte is only a line break.
            for cut in (0, 1, 40, size//3, size//2, size-70, size-2):
                with self.subTest(cut=cut):
                    self.refuse(self.raw[:cut], "invalid session JSON")
            with TemporaryDirectory() as folder:
                path = Path(folder) / "cut.json"
                path.write_bytes(self.raw[:size//2])
                with self.assertRaisesRegex(ReplayError, "invalid session JSON"):
                    host_snapshot.load(self.template, path)
            read.assert_not_called()

    def test_signed_but_invalid_state_is_refused(self):
        def edit(change):
            body = self.body()
            change(body["state"]["rows"], body)
            return signed(body)

        def find(rows, *head):
            return next(r for r in rows if r[:len(head)] == list(head))

        def stock(rows, _):
            player = find(rows, "object", "model.Player")
            rows[player[3][player[2].index("stock")][0]][1][0] += 1

        cases = {
            "unsupported state class": lambda rows, _: find(rows, "object", "model.Unit").__setitem__(1, "os.system"),
            "invalid state reference": lambda rows, _: rows.insert(0, ["list", [[5]]]),
            "unknown trusted input": lambda rows, _: find(rows, "input").__setitem__(1, "other"),
            "incomplete state for model.Unit": lambda rows, _: [
                find(rows, "object", "model.Unit")[i].pop() for i in (2, 3)],
            "invalid field for world.World": lambda rows, _: find(
                rows, "object", "world.World")[2].__setitem__(0, "time"),
            "world or observations differ": stock,
            "script states differ": lambda _, body: body["machines"].__setitem__("1", "0"*64),
            "recording differs": lambda _, body: body.__setitem__("session", "0"*64),
        }
        for reason, change in cases.items():
            with self.subTest(reason=reason):
                self.refuse(edit(change), reason)

    @skipUnless(os.name == "posix", "POSIX file mode")
    def test_referee_snapshot_is_private_at_creation_and_exclusive(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "both-seats.json"
            prev = os.umask(0o022)
            try:
                host_snapshot.save(self.match, path)
            finally:
                os.umask(prev)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                host_snapshot.save(self.match, path)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_files_are_created_once_and_have_no_script_source(self):
        for private in (b"defrule", b"xsArray", b"self.per", b"seat.xs", str(ROOT).encode()):
            self.assertNotIn(private, self.raw)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "match.json"
            signature = host_snapshot.save(self.match, path)
            with self.assertRaises(FileExistsError):
                host_snapshot.save(self.match, path)
            copy = host_snapshot.load(self.template, path, expected=signature)
        self.assertEqual(evidence(copy), evidence(self.match))


class SnapshotPublishTests(TestCase):
    """Saving creates a complete file or nothing."""
    module = host_snapshot

    @classmethod
    def setUpClass(cls):
        cls.root = make()
        cls.match = cls.root.fork()
        cls.match.run(4)

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "match.json"
        # Files of other calls or programs, also with a similar name.
        self.others = {"notes.txt": b"notes", ".sim-0.tmp": b"another call"}
        for name, raw in self.others.items():
            (self.folder / name).write_bytes(raw)

    def files(self):
        return {p.name: p.read_bytes() for p in self.folder.iterdir()}

    def test_a_full_disk_leaves_nothing_and_the_same_path_can_be_retried(self):
        partial = []

        def full(path, *args, **options):
            stream = open(path, *args, **options)
            write = stream.write

            class Full:
                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    stream.close()

                def write(self, raw):
                    write(raw[:100])
                    stream.flush()
                    partial.append((Path(path).parent, Path(path).stat()))
                    raise OSError(errno.ENOSPC, "No space left on device")
            return Full()

        with patch.object(host_restart, "open", full, create=True):
            with self.assertRaises(OSError) as caught:
                self.module.save(self.match, self.path)
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        folder, status = partial.pop()
        self.assertEqual((folder, status.st_size), (self.folder, 100))
        if os.name == "posix" and self.module is host_snapshot:
            self.assertEqual(stat.S_IMODE(status.st_mode) & 0o077, 0)
        self.assertEqual(self.files(), self.others)
        signature = self.module.save(self.match, self.path)
        self.assertEqual(evidence(self.module.load(self.root, self.path, expected=signature)),
                         evidence(self.match))
        self.assertEqual(self.files(), self.others | {"match.json": self.module.dumps(self.match)})

    def test_late_failures_leave_nothing(self):
        for name in ("fsync", "link"):
            with patch.object(host_restart.os, name, side_effect=OSError(errno.EIO, name)):
                with self.assertRaisesRegex(OSError, name):
                    self.module.save(self.match, self.path)
            self.assertEqual(self.files(), self.others)

    def test_an_existing_name_is_never_replaced(self):
        link = os.link

        def race(source, target):
            Path(target).write_bytes(b"first")
            link(source, target)

        # Another writer takes the name after this call has written its data.
        with patch.object(host_restart.os, "link", race), self.assertRaises(FileExistsError):
            self.module.save(self.match, self.path)
        with self.assertRaises(FileExistsError):
            self.module.save(self.match, self.path)
        self.assertEqual(self.files(), self.others | {"match.json": b"first"})

    @skipUnless(os.name == "posix", "POSIX symbolic links")
    def test_a_dangling_link_is_not_followed(self):
        self.path.symlink_to(self.folder / "elsewhere.json")
        with self.assertRaises(FileExistsError):
            self.module.save(self.match, self.path)
        self.assertTrue(self.path.is_symlink())
        self.assertFalse((self.folder / "elsewhere.json").exists())


class RestartPublishTests(SnapshotPublishTests):
    module = host_restart


class _Processes(list):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        for process in self:
            if process.poll() is None:
                process.kill()
            process.communicate()


class GraphTests(TestCase):
    classes = {"model.Order": Order, "model.Unit": Unit}

    def copy(self, value, **options):
        options = dict(classes=self.classes, inputs={}) | options
        return graph.load(json.loads(codec.encode(graph.dump(value, **options))), **options)

    def test_mapping_views_follow_only_their_own_backing_after_restore(self):
        a, b = {"x": 1}, {"x": 1}
        av, av2, bv = MappingProxyType(a), MappingProxyType(a), MappingProxyType(b)
        options = dict(classes=self.classes, inputs={})
        raw = graph.dump([av, b, bv, a, av2, av], **options)
        one, b2, other, a2, two, same = graph.load(json.loads(codec.encode(raw)), **options)
        self.assertIs(one, same)
        a2["x"] = 2
        self.assertEqual((one["x"], two["x"], other["x"], av["x"]), (2, 2, 1, 1))
        b2["y"] = 3
        self.assertEqual(other["y"], 3)
        self.assertNotIn("y", one)
        with self.assertRaises(TypeError):
            one["x"] = 4
        # Named immutable operator input remains an input, not a copied map.
        opts = dict(classes=self.classes, inputs={"trusted": av})
        self.assertIs(graph.load(graph.dump(av, **opts), **opts), av)
        # Never flatten a supported proxy when its backing cannot be established.
        with patch.object(graph, "get_referents", return_value=[]):
            with self.assertRaisesRegex(ReplayError, "cannot preserve state mapping view"):
                graph.dump(av, **options)

    def test_values_keep_type_order_and_sharing(self):
        random = Random(5)
        random.gauss(0, 1)
        shared = [1]
        value = {"b": shared, 2: shared, (1, "x"): (1, 1.0, True, None, -0.0), "f": Fraction(2, 6),
                 "q": deque([1, 2], 3), "c": Counter(a=2), "s": {3, 1}, "z": frozenset({("a", .5)}),
                 "raw": bytearray(b"\x00\xff"), "r": random, "o": Order(3, "move", point=(1, 2.5))}
        copy = self.copy(value)
        self.assertEqual(list(copy)[:3], ["b", 2, (1, "x")])
        self.assertIs(copy["b"], copy[2])
        self.assertEqual(repr(copy[1, "x"]), repr(value[1, "x"]))
        self.assertEqual({k: type(v) for k, v in copy.items()}, {k: type(v) for k, v in value.items()})
        for key in set(value) - {"r"}:
            self.assertEqual(copy[key], value[key])
        self.assertEqual(copy["q"].maxlen, 3)
        self.assertEqual([copy["r"].gauss(0, 1), copy["r"].random()], [random.gauss(0, 1), random.random()])

    def test_inputs_and_caches_never_enter_the_data(self):
        rules, unit = object(), Unit(1, 2, "scout", 0, 0, 5, Order(1, "idle"))
        options = dict(inputs={"rules": rules}, derived={("model.Unit", "order")})
        copy = self.copy([rules, unit, rules], **options)
        self.assertIs(copy[0], rules)
        self.assertIs(copy[2], rules)
        self.assertIsNone(copy[1].order)
        self.assertEqual(copy[1].kind, "scout")

    def test_unsupported_state_fails_while_writing(self):
        cycle = []
        cycle.append(cycle)
        for value in (cycle, len, lambda: 0, object(), float("nan"), float("inf"), int, {Order(1, "idle")}):
            with self.subTest(value=type(value).__name__), self.assertRaises(ReplayError):
                graph.dump([value], classes=self.classes, inputs={})

    def test_malformed_rows_are_refused(self):
        rows = ([["dict", [1, 2, 1, 3]]], [["set", [1, 1]]], [["dict", [1]]], [["list", [[0]]]], [["eval", "1"]],
                [["object", "model.Order", ["actor"], [1]]], [["object", "model.Order", ["__class__"], [1]]],
                [["deque", 1, [1, 2]]], [["fraction", 1, 0]], [["list", [{}]]], ["list"], [[]])
        for row in rows:
            with self.subTest(row=row), self.assertRaises((ReplayError, ValueError, TypeError)):
                graph.load({"root": [0], "rows": deepcopy(row)}, classes=self.classes, inputs={})


def timings(ticks=(30, 120, 300, 600)):
    """Seconds and bytes for one growing prefix. Machine-dependent, not a test."""
    template = make()
    match = template.fork()
    host_snapshot.engine_digest()
    print("tick  snapshot_bytes  dump_s  load_s  fork_s  restart_bytes  restart_load_s")
    for tick in ticks:
        match.run(tick)
        marks, results = [perf_counter()], []
        for call in (lambda: host_snapshot.dumps(match), lambda: host_snapshot.loads(template, results[0]),
                     match.fork, lambda: host_restart.dumps(match),
                     lambda: host_restart.loads(template, results[3])):
            results.append(call())
            marks.append(perf_counter())
        spent = [b-a for a, b in zip(marks, marks[1:])]
        assert evidence(results[1]) == evidence(results[4]) == evidence(match)
        print(f"{tick:4}  {len(results[0]):14}  {spent[0]:6.3f}  {spent[1]:6.3f}  {spent[2]:6.3f}  "
              f"{len(results[3]):13}  {spent[4]:14.3f}")


if __name__ == "__main__":
    timings()
