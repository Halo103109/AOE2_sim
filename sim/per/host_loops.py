"""Exact fast path for repeated unsuccessful object-ID probes.

Some PERs walk a huge sparse ID range. We can batch an interval where every
address probe misses, every tested comparison is stable, and the only writes
are integer counter increments or idempotent constant writes. All other loops
use normal dispatch.
"""
from collections import Counter
import re

from .language import ScriptError
from .register_ops import compare

_LOW, _HIGH = -(2**31), 2**31-1
_LITERAL = re.compile(r"[+-]?\d{1,10}")


class _Slow(Exception):
    pass


def _number(frame, raw):
    token = frame.resolve(raw)
    if not _LITERAL.fullmatch(token) or token in getattr(frame.service, "constants", {}):
        raise _Slow
    n = int(token)
    if not _LOW <= n <= _HIGH:
        raise _Slow
    return n


def _run(f, start, end, count, objects):
    calls, delta = Counter(), Counter()
    reads, writes, probes, fired = [], [], [], []
    fixed, stamped = set(), set()

    def goal(i):
        if not 1 <= i <= 16000:
            raise _Slow
        return f.goals.get(i, -1)+delta[i]

    def modify(row):
        if len(row) != 4 or row[2] not in ("c:+", "c:-"):
            raise _Slow
        key = _number(f, row[1])
        delta[key] += _number(f, row[3]) * (1 if row[2] == "c:+" else -1)
        value = goal(key)
        if not _LOW <= value <= _HIGH:
            raise _Slow
        writes.append((key, value))
        return True

    def test(row):
        op = row[0]
        if op == "up-modify-goal":
            calls[op] += 1
            return modify(row)
        calls[op] += 1
        if row in (("true",), ("false",)):
            return op == "true"
        if op == "up-set-target-by-id" and len(row) == 3 and row[1] == "g:":
            key = _number(f, row[2])
            index = goal(key)
            if index in objects:
                raise _Slow
            probes.append((key, index))
            return False
        if op == "up-point-explored" and len(row) == 4 and ":" not in row[2]:
            # Within a scan, visibility is read-only. Require both coordinates
            # untouched for the entire loop, including writes later in the body.
            key = _number(f, row[1])
            if not 1 <= key < 16000:
                raise _Slow
            _number(f, row[3])
            fixed.update((key, key+1))
            return f.service.invoke(f, row, True)
        # Within this restricted body these facts have no mutable inputs:
        # no reservations, unit changes, clock advance or strategic writes.
        # Dynamic comparisons must still be evaluated one step at a time.
        if getattr(f.service, "static_constants", False) and (
                op == "current-age" and len(row) == 3 and ":" not in row[1]
                or op == "unit-type-count" and len(row) == 4 and ":" not in row[2]
                or op == "can-afford-building" and len(row) == 2):
            return f.service.invoke(f, row, True)
        if op == "game-time" and len(row) == 3 and ":" not in row[1]:
            return compare(f.seconds, row[1], _number(f, row[2]))
        if op == "goal" and len(row) == 3:
            i = _number(f, row[1])
            diff = goal(i)-_number(f, row[2])
            reads.append((diff, i, None))
            return diff == 0
        if op == "up-compare-goal" and len(row) == 4:
            key = _number(f, row[1])
            tag, sep, sign = row[2].partition(":")
            raw = _number(f, row[3])
            other = None
            if not sep or tag == "c":
                sign = sign if sep else tag
                right = raw
            elif tag == "s" and 0 <= raw <= 511:
                right = f.sn.get(raw, 0)
            elif tag == "g":
                other = raw
                right = goal(other)
            else:
                raise _Slow
            diff = goal(key)-right
            reads.append((diff, key, other))
            return compare(diff, sign, 0)
        raise _Slow

    jumped = False
    for pc in range(start, end+1):
        if pc in f.state.disabled:
            raise _Slow
        # Attribute queries in speculative passes without changing the live PC.
        f._rule = pc
        rule = f.script.rules[pc]
        if not all(test(row) for row in rule.facts):
            continue
        fired.append(pc)
        for row in rule.actions:
            op = row[0]
            calls[op] += 1
            if op == "up-modify-goal":
                modify(row)
            elif op == "set-goal" and len(row) == 3:
                key = _number(f, row[1])
                if key not in f.goals or goal(key) != _number(f, row[2]):
                    raise _Slow
                fixed.add(key)
                stamped.add(key)
            elif pc == end and (
                op == "up-jump-rule" and len(row) == 2 and end+1+_number(f, row[1]) == start or
                op == "up-jump-direct" and len(row) == 3 and row[1] == "c:" and _number(f, row[2]) == start
            ):
                # A jump does not truncate the remaining commands. The
                # scalar interpreter handles any non-terminal jump.
                if row is not rule.actions[-1]:
                    raise _Slow
                jumped = True
            else:
                raise _Slow

    if fixed.intersection(delta):
        raise _Slow
    if not jumped or not probes or not all(abs(delta[i]) == 1 for i, _ in probes):
        raise _Slow
    # On iteration j the observed values differ from this dry pass by j*delta.
    # Never cross zero in a tested difference, wrap a write, or pass a live ID.
    for key, value in writes:
        slope = delta[key]
        if slope:
            boundary = _HIGH if slope > 0 else _LOW
            count = min(count, 1+(boundary-value)//slope)
    for diff, left, right in reads:
        slope = delta[left]-delta[right]
        if slope and diff*slope <= 0:
            count = min(count, (abs(diff)+abs(slope)-1)//abs(slope))
    for key, position in probes:
        slope = delta[key]
        count = min(count, min(((h-position)*slope for h in objects if (h-position)*slope > 0),
                               default=count))
    if count < 2:
        return 0
    for key, step in delta.items():
        f.goals[key] = f.goals.get(key, -1) + count*step
    for key in stamped.union(delta):
        f.tiles.pop(key, None)
    f.fired.extend(fired*count)
    f.state.counters.update({op: n*count for op, n in calls.items()})
    return count*(end-start+1)


def advance(frame, start, end, left, objects):
    """Never cross a PC budget or introduce a new error on an unsupported body."""
    if start < 0 or end-start not in range(1, 16) or left < 2*(end-start+1):
        return 0
    try:
        return _run(frame, start, end, left//(end-start+1), objects)
    except (_Slow, ScriptError):
        return 0
