"""Exact restore points of a live battle, and new battles that start from one.

A replay frame is only a picture. A point holds the complete state: the world with its
random streams, every controller's memory, timers and random streams, the last batch of
receipts and the counters shown in the page. It is written with the same closed, versioned
state table as sim.per.host_snapshot, never with pickle.

Rules, scripts and catalogs are not in a point. They come from a battle built again from
the same configuration, and are compared by content first. A restored battle is encoded
once more and must give the same digest, otherwise nothing is returned.
"""
from __future__ import annotations

from copy import copy
from dataclasses import asdict, dataclass
from hashlib import sha256
from importlib.resources import files
import json
import zlib

from .. import armies, formations
from ..per.host_controller import HostController
from ..per.host_restart import _tree
from ..per.host_snapshot import CLASSES, DERIVED, controller_binding, engine_digest, named_inputs
from ..session import codec, graph
from ..session.codec import ReplayError, keys, require

SCHEMA = "sim.studio.points.v2"
UNBOUND = "sim.studio.points.v1"      # named its replay, but did not cover the content
MAX_PACKED = 24 * 1024**2
MAX_POINTS = 256
MAX_STATE = 256 * 1024**2
_CLASSES = {**CLASSES, **graph.registry((armies, formations))}
_COUNTERS = ("decisions", "orders", "failed", "approximations", "latest", "hits", "impacts", "interventions",
             "tracks")
_PARTS = ("world", "controllers", "flight", "binding", *_COUNTERS)


def _studio():
    """Studio drives the match, so its own sources are part of the state version."""
    result = sha256()
    for item in sorted(files(__package__).iterdir(), key=lambda p: p.name):
        if item.name.endswith(".py"):
            result.update(item.name.encode() + b"\n" + item.read_bytes().replace(b"\r\n", b"\n"))
    return result.hexdigest()


STUDIO = _studio()


def version():
    require(_studio() == STUDIO, "本机程序在运行期间已更新，请重新启动 Studio")
    return [engine_digest(), STUDIO]


def _scripts(battle):
    return {k: ai for k, ai in sorted(battle.s.controllers.items()) if isinstance(ai, HostController)}


def bindings(battle):
    """Content of everything a point refers to by name, plus the untouched opening."""
    return dict(initial=battle._initial, rules=battle.world.rules.fingerprint,
                periods={str(k): v for k, v in sorted(battle.s.periods.items())},
                scripts={str(k): codec.digest(_tree(controller_binding(ai)))
                         for k, ai in _scripts(battle).items()})


def _inputs(battle):
    result = dict(battle.world.rules.snapshot_items())
    for seat, ai in _scripts(battle).items():
        result.update(named_inputs(seat, ai))
    return result


def encode(battle):
    # Settle pending sightings first, as every frame and observation of this tick does.
    battle.world._refresh()
    # Direct forks have no archive header. The graph points to scripts by name,
    # so checking the decoded controller alone cannot identify the source script.
    state = dict(world=battle.world, controllers=battle.s.controllers,
                 binding=codec.digest(bindings(battle)),
                 # Battle keys these rows by object identity, which no file can keep.
                 flight=list(battle.flight.values()),
                 **{name: getattr(battle, name) for name in _COUNTERS})
    return codec.encode(graph.dump(state, classes=_CLASSES, inputs=_inputs(battle), derived=DERIVED))


@dataclass(frozen=True, slots=True)
class Point:
    tick: int
    state: str      # sha256 of the complete encoded state
    blob: bytes     # immutable, so no later battle can change it


def freeze(battle):
    raw = encode(battle)
    return Point(battle.world.tick, sha256(raw).hexdigest(), zlib.compress(raw, 1))


def restore(point, battle):
    """Install a point in a battle that was just built from the same configuration."""
    if battle.world.tick or battle.interventions:
        raise ValueError("a point requires a fresh Battle")
    try:
        require(type(point.tick) is int and point.tick >= 0, "拍号无效")
        unpack = zlib.decompressobj()
        raw = unpack.decompress(point.blob, MAX_STATE)
        # The digest covers only the decompressed state. A point must contain
        # exactly one complete stream, even when no archive header is present.
        require(unpack.eof and not unpack.unused_data and not unpack.unconsumed_tail
                and sha256(raw).hexdigest() == point.state, "摘要不符")
        state = graph.load(json.loads(raw), classes=_CLASSES, inputs=_inputs(battle), derived=DERIVED)
        keys(state, *_PARTS)
        world = state["world"]
        require(world.tick == point.tick and world.outcome is None
                and state["controllers"].keys() == battle.s.controllers.keys(), "内容不完整")
        # Direct in-memory forks do not pass through the .points header.
        # Check PER policy options before replacing any part of the new battle.
        for seat, fresh in _scripts(battle).items():
            restored = state["controllers"][seat]
            require(isinstance(restored, HostController) and controller_binding(restored) == controller_binding(fresh),
                    "恢复点的 PER 控制器配置与当前开局不一致")
        fresh_w = battle.world.systems.wildlife if battle.world.systems is not None else None
        restored_w = world.systems.wildlife if world.systems is not None else None
        require((fresh_w is None) == (restored_w is None), "恢复点与当前对局的野生动物启用状态不一致")
        if restored_w is not None:
            require(
                restored_w.config == fresh_w.config
                and restored_w.provenance == fresh_w.provenance
                and restored_w.release_verified == fresh_w.release_verified
                and restored_w.opening_verified == fresh_w.opening_verified
                and restored_w.verified == fresh_w.verified,
                "恢复点的野生动物配置与当前开局绑定不符",
            )
            restored_w.verify_rules(world.rules)
            restored_w.audit(world)
            require(
                restored_w.release_verified == fresh_w.release_verified
                and restored_w.opening_verified == fresh_w.opening_verified
                and restored_w.verified == fresh_w.verified,
                "恢复点的野生动物核验状态与当前开局绑定不符",
            )
        require(state["binding"] == codec.digest(bindings(battle)),
                "恢复点的开局、决策周期或 PER 控制器与当前配置不一致")
        # Verify the decoded graph before installing even one field on the destination.
        candidate = copy(battle)
        candidate.s = copy(battle.s)
        candidate.world = candidate.s.world = world
        candidate.s.controllers = state["controllers"]
        candidate.flight = {id(row[0]): row for row in state["flight"]}
        for name in _COUNTERS:
            setattr(candidate, name, state[name])
        require(sha256(encode(candidate)).hexdigest() == point.state, "还原后的世界或控制器状态不一致")
        battle.world = battle.s.world = world
        battle.s.controllers = state["controllers"]
        battle.flight = candidate.flight
        for name in _COUNTERS:
            setattr(battle, name, state[name])
        return battle
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, ArithmeticError,
            AssertionError, RecursionError, zlib.error) as exc:
        raise ReplayError(f"第 {point.tick} 拍的恢复点无法使用：{exc}") from exc


class Points:
    """Bounded in-memory points. When full, halve their number, never their content."""

    def __init__(self, battle, *, budget=MAX_PACKED, limit=MAX_POINTS):
        # Powers of two, so that points share ticks with the thinned replay frames.
        self.stride = 32 if battle.s.mode == "arena" else 64
        self.budget, self.limit = budget, limit
        self.rows, self.reason = [], ""
        self.capture(battle, True)

    def capture(self, battle, force=False):
        """Never raises: a match must go on when its state cannot be written."""
        tick = battle.world.tick
        if battle.closed or not force and tick % self.stride:
            return
        if self.rows and self.rows[-1].tick == tick:
            if not force:
                return
            self.rows.pop()     # an intervention changes the state within one tick
        try:
            self.rows.append(freeze(battle))
            self.reason = ""
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            self.reason = f"第 {tick} 拍的完整状态无法保存：{exc}"[:300]
            return
        while len(self.rows) > 2 and (len(self.rows) > self.limit
                                      or sum(len(p.blob) for p in self.rows) > self.budget):
            self.stride *= 2
            first, *middle, last = self.rows
            self.rows = [first, *(p for p in middle if p.tick % self.stride == 0), last]

    @property
    def ticks(self):
        return [p.tick for p in self.rows]

    def at(self, tick):
        return find(self.rows, tick, self.reason)


def find(rows, tick, reason=""):
    if type(tick) is not int:
        raise ValueError("恢复点编号无效")
    for row in rows:
        if row.tick == tick:
            return row
    near = sorted(sorted((p.tick for p in rows), key=lambda t: abs(t-tick))[:2])
    hint = "，最近的精确恢复点为第 " + "、".join(map(str, near)) + " 拍" if near else "，也没有可用的恢复点"
    raise ValueError(f"第 {tick} 拍没有保存完整状态，不能从这里分支{hint}。{reason}")


@dataclass(frozen=True, slots=True)
class Saved:
    """Identity of one written replay file."""
    name: str
    sha256: str     # of the complete gzip file
    run: str


def pack(battle, points, saved):
    """One JSON header line, then the compressed points. Listing reads only the header."""
    require(saved.run == battle.run["id"], "回放与恢复点不属于同一场对局")
    body = dict(schema=SCHEMA, version=version(), replay=asdict(saved), run=battle.run["id"],
                mode=battle.s.mode, config=battle.s.source, bindings=bindings(battle),
                points=[[p.tick, p.state, len(p.blob)] for p in points.rows])
    head = codec.encode(dict(payload=body, sha256=codec.digest(body)))
    return b"".join((head, b"\n", *(p.blob for p in points.rows)))


def header(stream, replay):
    """Check and return the header. The stream then stands at the first point.

    ``replay`` is a file name. The caller compares the file itself with ``body["replay"]``.
    """
    try:
        line = stream.readline(4 * 1024**2)
        require(line.endswith(b"\n"), "header")
        data = json.loads(line)
        keys(data, "payload", "sha256")
        body = data["payload"]
        require(codec.digest(body) == data["sha256"] and body["schema"] in (SCHEMA, UNBOUND), "header")
        keys(body, "schema", "version", "replay", "run", "mode", "config", "bindings", "points")
        if bound := body["schema"] == SCHEMA:
            keys(body["replay"], "name", "sha256", "run")
            require(body["replay"]["name"] == replay and body["replay"]["run"] == body["run"], "header")
        require(all(type(n) is int and n >= 0 for t, _, size in body["points"] for n in (t, size)), "header")
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ReplayError("恢复点文件已损坏，或不属于这份回放") from exc
    require(bound, "恢复点由旧版保存，没有绑定回放内容，只能观看，不能从中分支")
    require(body["version"] == version(), "恢复点由另一版本的模拟器保存，不能精确恢复")
    return body


def pick(stream, body, tick):
    rows = [Point(t, state, b"") for t, state, _ in body["points"]]
    row = find(rows, tick)
    sizes = [size for _, _, size in body["points"]]
    index = rows.index(row)
    require(sizes[index] <= MAX_PACKED, "恢复点过大")
    stream.seek(sum(sizes[:index]), 1)
    return Point(row.tick, row.state, stream.read(sizes[index]))
