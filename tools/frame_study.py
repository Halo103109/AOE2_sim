"""Offline, frames-only comparison for trusted, single-view snapshot JSONL."""
from __future__ import annotations

import argparse
import gzip
import json
import math
import random
import statistics
import struct
import sys
import zlib
from pathlib import Path
from time import perf_counter_ns

# Frame count, key interval, then one absolute offset per block and an EOF offset.
HEADER = struct.Struct("<QQ")
OFFSET = struct.Struct("<Q")
SEED = 157


class StudyError(ValueError):
    """Only fixed, public error codes may be reported by the CLI."""


def compact(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise StudyError("duplicate_key")
    return obj


def snapshots(lines):
    """Keep the JSON data model, including the insertion order of every object."""
    previous = owners = None
    for line in lines:
        frame = json.loads(line, object_pairs_hook=_unique)
        if not isinstance(frame, dict) or type(frame.get("tick")) is not int or frame["tick"] < 0:
            raise StudyError("invalid_tick")
        if previous is not None and frame["tick"] != previous + 1:
            raise StudyError("discontinuous_ticks")
        # Battle emits one stats row per observed seat, including defeated seats.
        visible = frozenset(row["owner"] for row in frame.get("stats", []))
        if owners is not None and visible != owners:
            raise StudyError("mixed_views")
        previous, owners = frame["tick"], visible
        yield frame
    if previous is None:
        raise StudyError("empty_input")


def _diff(old, new):
    """None means unchanged. [value] replaces even with null. [shape, edits] patches."""
    if type(old) is not type(new):
        return [new]
    if isinstance(new, dict):
        shape = list(new) if list(old) != list(new) else None
        pairs = new.items()
    elif isinstance(new, list):
        shape = len(new) if len(old) != len(new) else None
        pairs = enumerate(new)
    else:
        if isinstance(new, float) and new == old == 0:
            return None if math.copysign(1, new) == math.copysign(1, old) else [new]
        return None if old == new else [new]

    # Row numbers are local to the array. No deduplication or persistent
    # identities, even when a row moves, disappears, or changes its kind.
    edits = []
    for key, value in pairs:
        present = key in old if isinstance(old, dict) else key < len(old)
        change = _diff(old[key], value) if present else [value]
        if change is not None:
            edits.append([key, change])
    return [shape, edits] if shape is not None or edits else None


def _apply(old, patch):
    # Copy changed containers only. Previously yielded frames stay intact.
    if len(patch) == 1:
        return patch[0]
    shape, edits = patch
    if shape is None:
        result = old.copy()
    elif isinstance(old, dict):
        result = {key: old.get(key) for key in shape}
    else:
        result = old[:shape] + [None] * max(0, shape - len(old))
    for key, change in edits:
        result[key] = _apply(result[key], change)
    return result


def _gzip(value):
    return gzip.compress(compact(value), compresslevel=2, mtime=0)


def pack(frames, interval):
    """The resulting bytes alone suffice for both sequential and indexed reads."""
    if not frames or type(interval) is not int or interval <= 0:
        raise ValueError("invalid block parameters")
    starts = range(0, len(frames), interval)
    data = bytearray(HEADER.pack(len(frames), interval))
    data.extend(bytes(OFFSET.size * (len(starts) + 1)))
    for block, start in enumerate(starts):
        OFFSET.pack_into(data, HEADER.size + block * OFFSET.size, len(data))
        rows = [frames[start]]
        for i in range(start + 1, min(start + interval, len(frames))):
            rows.append(_diff(frames[i - 1], frames[i]))
        data.extend(_gzip(rows))
    OFFSET.pack_into(data, HEADER.size + len(starts) * OFFSET.size, len(data))
    return bytes(data)


def _block(data, block, count, interval):
    start, end = struct.unpack_from("<QQ", data, HEADER.size + block * OFFSET.size)
    blocks = (count + interval - 1) // interval
    index_size = HEADER.size + (blocks + 1) * OFFSET.size
    if not index_size <= start < end <= len(data) or (block == 0 and start != index_size):
        raise ValueError("invalid block offset")
    if block == blocks - 1 and end != len(data):
        raise ValueError("invalid end offset")
    rows = json.loads(gzip.decompress(data[start:end]))
    if len(rows) != min(interval, count - block * interval):
        raise ValueError("invalid block length")
    frame = rows[0]
    yield frame
    for patch in rows[1:]:
        frame = _apply(frame, patch)
        yield frame


def decode(data):
    count, interval = HEADER.unpack_from(data)
    for start in range(0, count, interval):
        yield from _block(data, start // interval, count, interval)


def read_frame(data, index):
    count, interval = HEADER.unpack_from(data)
    if not 0 <= index < count:
        raise IndexError("frame outside window")
    block, within = divmod(index, interval)
    frames = _block(data, block, count, interval)
    for _ in range(within):
        next(frames)
    return next(frames)


def _check(frame, expected):
    # Python equality hides object order, True == 1 == 1.0 and -0.0 == 0.0.
    if compact(frame) != expected:
        raise StudyError("frame_mismatch")


def verify(data, originals):
    """Check every frame in sequence, then both ends of each block out of order."""
    for frame, original in zip(decode(data), originals, strict=True):
        _check(frame, original)
    _, interval = HEADER.unpack_from(data)
    for start in reversed(range(0, len(originals), interval)):
        end = min(start + interval, len(originals)) - 1
        _check(read_frame(data, end), originals[end])
        if start != end:
            _check(read_frame(data, start), originals[start])


def _sample(frames, originals, hz):
    """Project Tape's match capture rules on this window, forcing both ends."""
    stride = 2 * hz
    kept = []
    size = packed = 0
    for i, (frame, raw) in enumerate(zip(frames, originals, strict=True)):
        tick = frame["tick"]
        if i not in (0, len(frames) - 1) and tick % stride:
            continue
        n = len(zlib.compress(raw, level=1))
        kept.append((i, tick, len(raw), n))
        size += len(raw)
        packed += n
        while len(kept) > 2 and (size > 48 * 1024**2 or packed > 24 * 1024**2 or len(kept) > 3600):
            stride *= 2
            kept = [row for row in kept[:-1] if row[1] % stride == 0] + [kept[-1]]
            size = sum(row[2] for row in kept)
            packed = sum(row[3] for row in kept)
    sampled = [frames[row[0]] for row in kept]
    return {"stride": stride, "frames": len(kept), "gzip_bytes": len(_gzip(sampled))}


def _timed(func, *args):
    start = perf_counter_ns()
    value = func(*args)
    return value, (perf_counter_ns() - start) / 1e6


def _whole_frame(data, index):
    return json.loads(gzip.decompress(data))[index]


def _seeks(reader, data, order, originals):
    times = []
    for i in order:
        frame, elapsed = _timed(reader, data, i)
        _check(frame, originals[i])
        times.append(elapsed)
    p95 = sorted(times)[math.ceil(len(times) * .95) - 1]
    return {"median_ms": round(statistics.median(times), 6), "p95_ms": round(p95, 6)}


def study(lines, interval=32, reads=16, hz=None):
    """Measure from parsed snapshots. Save the reference bytes before encoding."""
    frames = list(snapshots(lines))
    originals = [compact(f) for f in frames]
    count = len(frames)
    order = random.Random(SEED).sample(range(count), min(reads, count))
    result = {"frames": count, "first_tick": frames[0]["tick"], "last_tick": frames[-1]["tick"],
              "interval": interval, "reads": len(order)}
    whole, whole_ms = _timed(_gzip, frames)
    data, block_ms = _timed(pack, frames, interval)
    if hz is not None:
        result["match_sample"] = _sample(frames, originals, hz)
    del frames

    for frame, raw in zip(json.loads(gzip.decompress(whole)), originals, strict=True):
        _check(frame, raw)
    verify(data, originals)
    blocks = (count + interval - 1) // interval
    index_size = HEADER.size + (blocks + 1) * OFFSET.size
    result["whole"] = {
        "bytes": len(whole), "encode_ms": round(whole_ms, 6),
        "seek": _seeks(_whole_frame, whole, order, originals),
    }
    result["chunked"] = {
        "blocks": blocks, "index_bytes": index_size, "bytes": len(data),
        "encode_ms": round(block_ms, 6), "seek": _seeks(read_frame, data, order, originals),
    }
    result.update(verified=True, ratio=len(data) / len(whole), continue_evaluation=2 * len(data) < len(whole))
    return result


def demo():
    """Capture two independent JSONL streams in memory with the public example only."""
    from types import SimpleNamespace

    from sim import reset
    from sim.studio.battle import Battle

    world = reset(Path(__file__).resolve().parents[1] / "sim/examples/crossfire.json")
    battle = Battle(SimpleNamespace(world=world, scripts={}, periods=dict.fromkeys(world.players, 1),
                                    controllers=dict.fromkeys(world.players, lambda view: ())))
    streams = [[], []]
    while True:
        for seat, lines in zip((None, 3), streams, strict=True):
            lines.append(compact(battle.snapshot(seat)).decode("utf-8") + "\n")
        if battle.closed:
            break
        battle.advance(1)
        if battle.error:
            raise StudyError("demo_failed")
    return world.hz, streams


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes the entire offending argument, including paths.
        self.exit(2, '{"error":"invalid_arguments"}\n')


def main(argv=None):
    parser = _Parser(prog="python -m tools.frame_study", description=__doc__, allow_abbrev=False)
    parser.add_argument("files", nargs="*", type=Path, help="one UTF-8 JSONL per view, in report order")
    parser.add_argument("--demo", action="store_true", help="run the public crossfire scenario")
    parser.add_argument("--interval", type=int, default=32, help="frames per independent block (default 32)")
    parser.add_argument("--reads", type=int, default=16, help="random seeks per format (default 16)")
    parser.add_argument("--hz", type=int, help="also project match sampling at this tick rate")
    args = parser.parse_args(argv)
    if (args.demo == bool(args.files) or not 0 < args.interval < 2**64 or args.reads <= 0
            or args.hz is not None and (args.demo or args.hz <= 0)):
        parser.error("invalid arguments")

    reports = []
    try:
        if args.demo:
            hz, streams = demo()
            for lines in streams:
                reports.append(study(lines, args.interval, args.reads, hz))
        else:
            for path in args.files:
                with path.open(encoding="utf-8") as lines:
                    reports.append(study(lines, args.interval, args.reads, args.hz))
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, EOFError,
            zlib.error, struct.error, IndexError) as exc:
        code = str(exc) if isinstance(exc, StudyError) else "invalid_input_or_verification_failed"
        print(json.dumps({"error": code, "stream": len(reports) + 1}), file=sys.stderr)
        return 1
    print(json.dumps({"streams": reports}, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
