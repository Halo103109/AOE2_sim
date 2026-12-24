"""Restart a synthetic PER/XS match in a new interpreter with another hash seed.

The file on disk is the ordinary host_restart document. Both processes build
the trusted inputs with make(), so no script or object crosses the boundary.

VersionBindingTests update a private copy of the sources under a running
process. This module must not import host_snapshot at the top: its first import
after the update is one of the cases.
"""
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from sim import Order
from sim.match import Match
from sim.per import host_restart
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.sources import MappingSource
from sim.session import ReplayError

ROOT = Path(__file__).resolve().parents[2]
SPLIT, END = 5, 71
PER = b"""(include "seat")
(defrule (true) => (set-strategic-number sn-food-gatherer-percentage 60)
  (set-strategic-number sn-wood-gatherer-percentage 40) (enable-timer 1 3) (disable-self))
(defrule (true) => (generate-random-number 100) (xs-script-call "Count"))
(defrule (timer-triggered 1) => (up-modify-goal 60 c:+ 1) (disable-timer 1) (enable-timer 1 4))
(defrule (goal 51 1) => (train villager))
"""
XS = b"""
int value = 0;
int history = -1;
void Count() {
    if (history == -1) { history = xsArrayCreateInt(3, 0, "h"); }
    value = value+1;
    int roll = xsGetRandomNumberMax(3);
    xsArraySetInt(history, roll, xsArrayGetInt(history, roll)+value);
    xsSetGoal(51, roll);
}
"""


def make(seed=0, **options):
    """The only source of trusted inputs, in this process and in the child."""
    package = Package(MappingSource({"self.per": PER, "seat.xs": XS}), "self.per")
    return ScriptMatch(Match(teams=(1, 2, 3)), {1: package, 2: package}, humans=(3,), seed=seed,
                       schedules={1: Schedule(every=2, auto_gather=True),
                                  2: Schedule(every=3, auto_gather=True)}, **options)


def advance(match, until):
    """Seat 3 overfills its queue once before and once after the split."""
    while match.turn.tick < until:
        orders = []
        if match.turn.tick in (2, 8):
            own = match.observe(3).own
            center = next(u.id for u in own if u.kind == "town_center")
            orders = [Order(center, "train", item="villager")] * 5
        match.step({3: orders}, ticks=min(match.interval, until-match.turn.tick))


def evidence(match):
    """Live state and full receipts. The document also covers the recorded history."""
    game = match._game
    return json.loads(json.dumps(dict(
        turn=asdict(match.turn), world=game._world.checksum(), session=game.checksum,
        machines={k: host_restart.machine_digest(match._policy(k).ai) for k in match._scripts},
        receipts=[f["receipts"] for f in game._log],
        latest={k: [asdict(r) for r in match.frame(k).receipts] for k in game.seats},
        report=match.report(), document=sha256(host_restart.dumps(match)).hexdigest(),
    )))


def child(path, expected, seed):
    """Entry point of the new interpreter. Writes one JSON line."""
    result = dict(pid=os.getpid(), probe=hash("aoe2-sim"))
    root = make(int(seed))
    try:
        match = host_restart.load(root, path, expected=expected)
    except ReplayError as exc:
        result.update(rejected=str(exc), tick=root.turn.tick)
    else:
        result["split"] = evidence(match)
        advance(match, END)
        result["end"] = evidence(match)
    print(json.dumps(result))


class ProcessRestartTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix=".restart-", dir=Path(__file__).parent)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "restart.json"
        self.match = make().fork()
        advance(self.match, SPLIT)
        self.expected = host_restart.save(self.match, self.path)

    def spawn(self, hash_seed, *, seed=0):
        # A Windows child cannot start without SYSTEMROOT. Nothing else is inherited.
        env = {k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ}
        code = "import sys; from sim.tests.test_host_process_restart import child; child(*sys.argv[1:])"
        run = subprocess.run([sys.executable, "-B", "-S", "-c", code, str(self.path), self.expected, str(seed)],
                             cwd=ROOT, env=env | {"PYTHONHASHSEED": hash_seed}, text=True,
                             capture_output=True, timeout=300)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertNotEqual(result["pid"], os.getpid())
        return result

    def test_new_process_continues_to_the_same_state(self):
        self.assertEqual(self.match.turn.tick, SPLIT)
        for seat in (1, 2):
            self.assertNotEqual(SPLIT % self.match._policy(seat).schedule.every, 0)
        raw = self.path.read_bytes()
        body = json.loads(raw)["payload"]
        self.assertEqual(body["schema"], host_restart.SCHEMA)
        self.assertEqual({k for f in body["frames"] for k in f["manual"]}, {"3"})
        self.assertTrue(any(f["manual"]["3"] for f in body["frames"]))
        for private in (b"defrule", b"Count", b"self.per"):
            self.assertNotIn(private, raw)

        split = evidence(self.match)
        advance(self.match, END)
        end = evidence(self.match)
        # Equality is only useful if every kind of state moved after the split.
        for key in ("turn", "world", "session", "machines", "receipts", "report"):
            self.assertNotEqual(split[key], end[key], key)
        later = [r for batch in end["receipts"][len(split["receipts"]):] for r in batch]
        self.assertEqual({seat for seat, _, _ in later}, {1, 2, 3})
        self.assertEqual({bool(reason) for _, _, reason in later}, {True, False})

        seeds = [s for s in ("1", "2", "3") if s != os.environ.get("PYTHONHASHSEED")][:2]
        probes = {hash("aoe2-sim")}
        for hash_seed in seeds:
            result = self.spawn(hash_seed)
            probes.add(result["probe"])
            for stage, expected in (("split", split), ("end", end)):
                self.assertEqual(set(result[stage]), set(expected))
                for key in expected:
                    with self.subTest(hash_seed=hash_seed, stage=stage, part=key):
                        self.assertEqual(result[stage][key], expected[key])
        self.assertEqual(len(probes), 3, "the processes must hash strings differently")
        self.assertEqual(self.path.read_bytes(), raw)

    def test_new_process_rejects_another_input(self):
        # The same file is valid here, so only the changed input can be at fault.
        restored = host_restart.load(make(), self.path, expected=self.expected)
        self.assertEqual(evidence(restored), evidence(self.match))
        result = self.spawn("1", seed=12)
        self.assertIn("does not match these scripts or this scenario", result["rejected"])
        self.assertEqual(result["tick"], 0)
        self.assertNotIn("end", result)


BEFORE, AFTER = b"frame.state.passes += 1", b"frame.state.passes += 2"


def update(root):
    """Install a version with other interpreter results, as an update in place would."""
    source = Path(root) / "sim/per/host_vm.py"
    raw = source.read_bytes()
    assert raw.count(BEFORE) == 1
    source.write_bytes(raw.replace(BEFORE, AFTER))
    return source, raw


def attempt(call):
    try:
        call()
    except ReplayError as exc:
        return str(exc)
    return "accepted"


def write_child(folder, reverse):
    """Save one match at SPLIT in both formats, then continue it to END."""
    from sim.per import host_snapshot
    folder = Path(folder)
    match = make(reverse=reverse == "True").fork()
    advance(match, SPLIT)
    expected = host_snapshot.save(match, folder / "snapshot.json")
    host_restart.save(match, folder / "restart.json")
    result = dict(expected=expected, split=evidence(match))
    advance(match, END)
    print(json.dumps(result | dict(end=evidence(match))))


def read_child(folder, reverse, expected):
    """Load without executing any history and continue to END."""
    from sim.per import host_snapshot
    from sim.tests.test_host_snapshot import Calls
    root = make(reverse=reverse == "True")
    with Calls() as calls:
        match = host_snapshot.load(root, Path(folder) / "snapshot.json", expected=expected)
    result = dict(calls=calls, split=evidence(match))
    advance(match, END)
    print(json.dumps(result | dict(end=evidence(match))))


def refuse_child(folder):
    """Only try to load. Used by a process that started with the updated sources."""
    from sim.per import host_snapshot
    print(json.dumps(attempt(lambda: host_snapshot.load(make(), Path(folder) / "snapshot.json"))))


def update_child(folder, newer, early):
    """Run to SPLIT, update the sources, and only then use snapshots for the first time."""
    if early == "True":
        from sim.per import host_snapshot
    folder, root = Path(folder), make()
    match = root.fork()
    advance(match, SPLIT)
    imported = "sim.per.host_snapshot" in sys.modules
    source, original = update(Path.cwd())
    from sim.per import host_snapshot
    path = folder / "late.json"
    refused = dict(load=attempt(lambda: host_snapshot.load(root, newer)),
                   save=attempt(lambda: host_snapshot.save(match, path)),
                   dumps=attempt(lambda: host_snapshot.dumps(match)),
                   own=attempt(lambda: host_snapshot.load(root, folder / "snapshot.json")))
    result = dict(imported=imported, refused=refused, files=sorted(p.name for p in folder.iterdir()),
                  tick=root.turn.tick, split=evidence(match))
    # The v1 record has no source version. It must still work here.
    replayed = host_restart.load(root, folder / "restart.json")
    result["replayed"] = evidence(replayed)
    advance(match, END)
    result["end"] = evidence(match)
    source.write_bytes(original)
    result["reinstalled"] = attempt(lambda: host_snapshot.save(match, folder / "again.json"))
    print(json.dumps(result))


class VersionBindingTests(TestCase):
    """Real processes on private copies of the public sources. The checkout is never edited."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def install(self, name):
        root = self.root / name
        shutil.copytree(ROOT / "sim", root / "sim", ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "studio", "viewer", "target", "*.md"))
        (root / "data").mkdir()
        return root

    def start(self, root, entry, *args):
        env = {k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ}
        code = (f"import sys; from sim.tests.test_host_process_restart import {entry}; "
                f"{entry}(*sys.argv[1:])")
        process = subprocess.Popen([sys.executable, "-B", "-S", "-c", code, *map(str, args)], cwd=root,
                                   env=env | {"PYTHONHASHSEED": str(len(args))}, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
        process.communicate()

    def result(self, process):
        out, err = process.communicate(timeout=300)
        self.assertEqual(process.returncode, 0, err)
        return json.loads(out)

    def test_unchanged_sources_continue_in_a_new_process(self):
        root = self.install("same")
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                data = root / "data" / str(reverse)
                data.mkdir()
                written = self.result(self.start(root, "write_child", data, reverse))
                read = self.result(self.start(root, "read_child", data, reverse, written["expected"]))
                self.assertEqual(set(read["calls"].values()), {0})
                for stage in ("split", "end"):
                    self.assertEqual(read[stage], written[stage], stage)
                self.assertNotEqual(written["split"]["machines"], written["end"]["machines"])

    def test_updated_sources_are_refused_in_both_directions(self):
        old, late, new = (self.install(name) for name in ("old", "late", "new"))
        update(new)
        writers = [self.start(root, "write_child", root / "data", False) for root in (old, new)]
        written, newer = map(self.result, writers)
        self.assertNotEqual(written["split"]["machines"], newer["split"]["machines"],
                            "the two versions must differ in state")
        # Both old installs start from the same files and hold the same records.
        for path in (old / "data").iterdir():
            shutil.copy(path, late / "data")
        other = self.start(new, "refuse_child", old / "data")
        runs = {early: self.start(root, "update_child", root / "data", new / "data/snapshot.json", early)
                for early, root in ((True, old), (False, late))}
        self.assertIn("written by another simulator version", self.result(other))
        for early, process in runs.items():
            result = self.result(process)
            with self.subTest(snapshot_module_loaded_before_update=early):
                self.assertEqual(result["imported"], early)
                for operation, reason in result["refused"].items():
                    self.assertIn("sources changed since this process started", reason, operation)
                self.assertEqual(result["files"], ["restart.json", "snapshot.json"])
                self.assertEqual(result["tick"], 0)
                # The running match and v1 replay are not affected by the update.
                self.assertEqual(result["split"], written["split"])
                self.assertEqual(result["replayed"], written["split"])
                self.assertEqual(result["end"], written["end"])
                self.assertEqual(result["reinstalled"], "accepted")
