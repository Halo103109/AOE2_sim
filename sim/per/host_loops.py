"""Exact fast path for repeated unsuccessful object-ID probes.

Some PERs walk a huge sparse ID range. We can batch an interval where every
address probe misses, every tested comparison is stable, and the only writes
are integer counter increments or idempotent constant writes. All other loops
use normal dispatch.
"""
from collections import Counter
import re
from types import MappingProxyType

from .language import ScriptError
from .register_ops import compare, signed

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


def _jump(f, rule):
    if len(rule.actions) == 1:
        row = rule.actions[0]
        if len(row) == 3 and row[:2] == ("up-jump-direct", "c:"):
            return _number(f, row[2])
    raise _Slow


def probe_loops(f, plans):
    """Compile the miss path of two common guarded object walks.

    The increment either precedes the negative ID test in the same rule or
    sits at the target of its forward jump. The existing affine batcher
    always declines this negation before reaching any other host operation.
    """
    result = {}
    rules = f.script.rules
    for pc, rule in enumerate(rules):
        if not pc or len(rule.facts) not in (1, 2):
            continue
        neg = rule.facts[-1]
        if (len(neg) != 2 or neg[0] != "not" or len(neg[1]) != 3
                or neg[1][:2] != ("up-set-target-by-id", "g:")):
            continue
        start = pc - 1
        prefix, rest = plans[start]
        if rest or len(prefix) != 1:
            continue
        op, _, reg, test, mode, operand, negative = prefix[0]
        if op != "up-compare-goal" or negative or mode not in ("s", "c"):
            continue
        try:
            if len(rule.facts) == 2:
                end = pc
            else:
                end = _jump(f, rule)
                if not pc < end < len(rules) or len(rules[end].facts) != 1:
                    continue
            update = rules[end].facts[0]
            if (_jump(f, rules[end]) != start or _number(f, neg[1][2]) != reg
                    or len(update) != 4 or update[0] != "up-modify-goal"
                    or update[2] not in ("c:+", "c:-") or _number(f, update[1]) != reg):
                continue
            delta = _number(f, update[3]) * (1 if update[2] == "c:+" else -1)
        except _Slow:
            continue
        result[end] = start, reg, test, mode, operand, delta
    return MappingProxyType(result)


def run_probes(f, plan, end, left, objects):
    """Evaluate each guard, increment and lookup. Leave hits to normal dispatch."""
    start, reg, test, mode, operand, delta = plan
    probe = start + 1
    if any(pc in f.state.disabled for pc in (start, probe, end)):
        return 0, 0
    early = probe == end
    width = 2 if early else 3
    limit = f.sn.get(operand, 0) if mode == "s" else operand
    cursor = f.goals.get(reg, -1)
    n = 0
    append = f.fired.append
    # Stop at a partial lap. The interpreter must still report the exact
    # budget error (or handle a real object) at its own source location.
    while left >= width and not test(cursor, limit):
        value = signed(cursor + delta)
        if (value if early else cursor) in objects:
            break
        if not early:
            append(probe)
        append(end)
        cursor = value
        n += 1
        left -= width
    if n:
        f.put(reg, cursor)
        calls = f.state.counters
        calls["up-compare-goal"] += n
        calls["up-set-target-by-id"] += n
        calls["up-jump-direct"] += (width-1)*n
        calls["up-modify-goal"] += n
    return n, n*width
