"""Portable, input-only restart for trusted PER/XS packages.

Loading never decides what code or files to open. The operator supplies a
fresh ScriptMatch. Only the manual seats' commands and scheduling boundaries
are stored. Re-execution is checked against the world and each interpreter.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import asdict, is_dataclass
from hashlib import sha256
import os
from pathlib import Path
from secrets import token_hex

from ..rules import integer
from ..session import codec
from ..session.codec import ReplayError, keys, require
from .language import ScriptError
from .worker_options import validate_worker_controller

SCHEMA = "sim.per.restart.v1"


def _tree(value):
    """Preserve key types, including seat-local (player, handle) pairs."""
    # Resolved script symbols alone can have tens of thousands of string leaves.
    # Built-in scalars already have the exact representation the codec requires.
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, Mapping):
        return ["dict", [[_tree(k), _tree(v)] for k, v in value.items()]]
    if isinstance(value, (set, frozenset)):
        return ["set", sorted((_tree(i) for i in value), key=codec.encode)]
    if isinstance(value, (tuple, list)):
        return [type(value).__name__, [_tree(i) for i in value]]
    if is_dataclass(value):
        return [type(value).__name__, _tree(asdict(value))]
    if isinstance(value, (bytes, bytearray)):
        return ["bytes", sha256(value).hexdigest()]
    return value


def machine_digest(controller):
    s = controller.state
    x = s.xs
    return codec.digest(_tree((
        s.seat, s.goals, s.strategic, s.timers, s.disabled, s.counters,
        s.approximations, s.memory, s.roll, s.ms, s.passes, s.random.getstate(),
        s.trace.chain, s.trace.total,
        x.values, x.arrays, x.default_reads, x.log, x.messages, x.random.getstate(),
    )))


def _validate_workers(match):
    for seat in match._scripts:
        policy = match._policy(seat)
        validate_worker_controller(policy.ai, schedule=policy.schedule)


def payload(match):
    _validate_workers(match)
    game = match._game
    manual = {str(seat) for seat in game.manual}
    frames = [{"ticks": f["ticks"],
               "manual": {k: v for k, v in f["orders"].items() if k in manual}}
              for f in game._log]
    return dict(schema=SCHEMA, inputs=match._input_digest, frames=frames, session=game.checksum,
                machines={str(k): machine_digest(match._policy(k).ai) for k in match._scripts})


def dumps(match):
    return codec.document(payload(match), match._limits)


def publish(path, raw, *, mode=0o666):
    """Create a complete file or none, without replacing an existing name.

    A hard link is atomic and fails if the name is taken. There is no fallback
    for file systems without hard links. A killed process can leave its
    temporary file behind, but never a partial file at the requested path.
    """
    path = Path(path)
    temporary = path.parent / f".sim-{token_hex(16)}.tmp"
    # Set creation mode atomically. chmod after open would expose hidden state
    # during the write.
    stream = open(temporary, "xb", opener=lambda name, flags: os.open(name, flags, mode))
    try:
        with stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    finally:
        # Only this call's own file. A failed cleanup must not hide the outcome.
        with suppress(OSError):
            os.unlink(temporary)


def save(match, path):
    """Create a local record, refusing to overwrite any existing file."""
    body = payload(match)
    raw = codec.document(body, match._limits)
    publish(path, raw)
    return codec.digest(body)


def _restore(template, envelope, expected):
    if template.turn.index != 0:
        raise ValueError("restart requires a fresh ScriptMatch")
    where = "header"
    try:
        keys(envelope, "payload", "sha256")
        body = envelope["payload"]
        keys(body, "schema", "inputs", "frames", "session", "machines")
        signature = codec.digest(body)
        require(signature == envelope["sha256"], "restart digest mismatch")
        require(expected is None or expected == signature, "unexpected restart digest")
        require(body["schema"] == SCHEMA and body["inputs"] == template._input_digest,
                "restart does not match these scripts or this scenario")
        require(type(body["machines"]) is dict and set(body["machines"]) ==
                {str(k) for k in template._scripts}, "wrong machines")
        frames = body["frames"]
        require(type(frames) is list and len(frames) <= template._limits.frames, "frame budget exceeded")
        # The original input digest cannot detect a template mutated after construction.
        _validate_workers(template)
        live = template.fork()
        for index, row in enumerate(frames):
            where = f"frame {index}"
            keys(row, "ticks", "manual")
            manual = row["manual"]
            require(type(manual) is dict and list(manual) == [str(k) for k in live.required]
                    and all(type(commands) is list for commands in manual.values()),
                    "unexpected manual input")
            live.step({k: manual[str(k)] for k in live.required}, ticks=integer(row["ticks"], 1))
        where = "result"
        require(codec.digest(payload(live)) == signature, "orders, world or script states diverged")
        return live
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, ScriptError,
            ArithmeticError, AssertionError, RecursionError) as exc:
        raise ReplayError(f"{where}: {exc}") from exc


def loads(template, raw, *, expected=None):
    return _restore(template, codec.decode(raw, template._limits), expected)


def load(template, path, *, expected=None):
    return _restore(template, codec.read(path, template._limits), expected)
