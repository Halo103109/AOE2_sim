"""Decode pure PER condition prefixes once. No evaluation of script text as code.

This can only read constants and integer registers. Any unknown, diagnostic
coercion, side effect or service call ends the prefix. The interpreter still
handles the remaining conditions in place, including their short circuits.
"""
from bisect import bisect_left

from .register_ops import _TESTS


class _Dynamic(Exception):
    pass


def decode(frame, rule, literal):
    def value(raw):
        name = frame.resolve(raw)
        if name == "my-player-number":
            return frame.seat
        if name in literal:
            return literal[name]
        if name in frame.service.constants and not name.lstrip("+-").isdecimal():
            return frame.service.constants[name]
        if not name or len(name) > 11 or not name.lstrip("+-").isdecimal():
            raise _Dynamic
        try:
            n = int(name)
        except ValueError as exc:
            raise _Dynamic from exc
        if not -(2**31) <= n < 2**31:
            raise _Dynamic
        return n

    def register(token, mode):
        if mode == "s":
            key = frame.resolve(token)
            if key in ("focus-player", "target-player"):
                raise _Dynamic
            if key.startswith("sn-") and key not in literal and key not in frame.service.constants:
                return key
            n = value(key)
            if not 0 <= n <= 511:
                raise _Dynamic
            return n
        if mode not in ("c", "g"):
            raise _Dynamic
        n = value(token)
        if mode == "g" and not 1 <= n <= 16000:
            raise _Dynamic
        return n

    prefix = []
    for row in rule.facts:
        neg = len(row) == 2 and row[0] == "not"
        if neg:
            row = row[1]
        op = row[0]
        try:
            if op in ("true", "false") and len(row) == 1:
                prefix.append((op, "c", int(op == "true"), _TESTS["=="], "c", 1, neg))
                continue
            elif op == "goal" and len(row) == 3:
                left, key, spec, rhs = "g", register(row[1], "g"), "==", row[2]
            elif op in ("up-compare-goal", "up-compare-sn", "strategic-number") and len(row) == 4:
                left = "g" if op == "up-compare-goal" else "s"
                key, spec, rhs = register(row[1], left), row[2], row[3]
            elif op == "game-time" and len(row) == 3:
                left, key, spec, rhs = "t", 0, row[1], row[2]
            else:
                break
            mode, sep, sign = spec.partition(":")
            if not sep:
                mode, sign = "c", spec
            if sign not in _TESTS:
                break
            operand = register(rhs, mode)
        except _Dynamic:
            break
        prefix.append((op, left, key, _TESTS[sign], mode, operand, neg))
    return tuple(prefix), rule.facts[len(prefix):]


def tables(rules, plans):
    """Index contiguous goal-dispatch tables. An action can change the key:
    resume from the rule *after* each hit and read the register again.
    """
    indexed = {}
    start = 0
    while start < len(plans):
        end = start
        values = {}
        while end < len(plans):
            prefix = plans[end][0]
            if not prefix or prefix[0][0] != "goal" or prefix[0][-1]:
                break
            if any(a[0] == "disable-self" for a in rules[end].actions):
                break
            current = prefix[0][2]
            if end != start and current != register:
                break
            register = current
            values.setdefault(prefix[0][5], []).append(end)
            end += 1
        if end-start >= 5:
            record = (start, end, register, values)
            indexed.update(dict.fromkeys(range(start, end), record))
        start = max(start+1, end)
    return indexed


def next_match(f, record, pc, stop):
    _, end, register, values = record
    indices = values.get(f.goals.get(register, -1), ())
    i = bisect_left(indices, pc)
    return min(stop, indices[i] if i < len(indices) else end)


def matches(f, plan):
    prefix, rest = plan
    for op, left, key, test, mode, operand, neg in prefix:
        f.op = op
        f.state.counters[op] += 1
        a = (f.goals.get(key, -1) if left == "g" else f.sn.get(key, 0) if left == "s"
             else f.seconds if left == "t" else key)
        b = operand if mode == "c" else f.goals.get(operand, -1) if mode == "g" else f.sn.get(operand, 0)
        if test(a, b) == neg:
            return False
    for row in rest:
        if not f.fact(row):
            return False
    return True
