"""Decode simple register actions once. No evaluation of script text as code.

A row qualifies only if every operand is fixed for one seat and one constant
table. The original num() supplies the decoded value. Named strategic numbers,
player tokens, service commands, diagnostics and malformed rows are not
decoded. A step checks its run-time exceptions before its first side effect
and hands them to Frame.dispatch, which stays the only source of errors.
"""
from operator import or_
import re

from .register_ops import _MATH, math32

_INTEGER = re.compile(r"[+-]?[0-9]{1,10}")
_LOW, _HIGH = -(2**31), 2**31-1
_MASK = 2**32-1


class _Dynamic(Exception):
    pass


def _complex(sign):
    return lambda old, rhs: math32(old, sign, rhs)


_DIVIDES = frozenset(("/", "z/", "%/", "mod"))
_OPERATIONS = _MATH | {sign: _complex(sign) for sign in (*_DIVIDES, "%*")}
_FLAGS = {"+": or_, "-": lambda old, mask: old & ~mask}


# Steps are (handler, original row, decoded operands...).
def _original(f, step):
    f.dispatch(step[1], False)


def _nothing(f, step):
    f.op = "do-nothing"
    f.state.counters["do-nothing"] += 1


def _disable(f, step):
    f.op = "disable-self"
    f.state.counters["disable-self"] += 1
    f.state.disabled.add(f.pc)


def _set_goal(f, step):
    _, _, key, value = step
    f.op = "set-goal"
    f.state.counters["set-goal"] += 1
    f.goals[key] = value


def _set_strategic(f, step):
    _, _, key, value = step
    f.op = "set-strategic-number"
    f.state.counters["set-strategic-number"] += 1
    f.sn[key] = value


def _modify_goal(f, step):
    """A goal and a fixed operand that is not a zero divisor."""
    _, _, op, key, operate, rhs = step
    f.op = op
    f.state.counters[op] += 1
    goals = f.goals
    goals[key] = ((operate(goals.get(key, -1), rhs) - _LOW) & _MASK) + _LOW


def _modify(f, step):
    _, row, op, strategic, key, operate, divides, mode, operand = step
    rhs = (operand if mode == "c" else f.goals.get(operand, -1) if mode == "g"
           else f.sn.get(operand, 0))
    if divides and rhs == 0:
        return f.dispatch(row, False)
    f.op = op
    f.state.counters[op] += 1
    bank, default = (f.sn, 0) if strategic else (f.goals, -1)
    bank[key] = ((operate(bank.get(key, default), rhs) - _LOW) & _MASK) + _LOW


def _jump(f, step):
    _, row, op, mode, operand = step
    if f.jumped:
        return f.dispatch(row, False)
    f.op = op
    f.state.counters[op] += 1
    if op == "up-jump-rule":
        f.next = f.pc + 1 + operand
    else:
        f.next = (operand if mode == "c" else f.goals.get(operand, -1) if mode == "g"
                  else f.sn.get(operand, 0))
    f.jumped = True


def _get_indirect(f, step):
    _, row, mode, operand, dest = step
    index = f.goals.get(operand, -1) if mode == "g" else f.sn.get(operand, 0) if mode == "s" else operand
    if not 1 <= index <= 16000:
        return f.dispatch(row, False)
    f.op = "up-get-indirect-goal"
    f.state.counters["up-get-indirect-goal"] += 1
    f.goals[dest] = ((f.goals.get(index, -1) - _LOW) & _MASK) + _LOW


def _set_indirect(f, step):
    _, row, mode, operand, tag, target = step
    index = f.goals.get(operand, -1) if mode == "g" else f.sn.get(operand, 0) if mode == "s" else operand
    if not 1 <= index <= 16000:
        return f.dispatch(row, False)
    f.op = "up-set-indirect-goal"
    f.state.counters["up-set-indirect-goal"] += 1
    value = f.goals.get(target, -1) if tag == "g" else f.sn.get(target, 0) if tag == "s" else target
    f.goals[index] = ((value - _LOW) & _MASK) + _LOW


def _decoder(f, literal):
    constants = f.service.constants

    def number(raw):
        name = f.resolve(raw)
        if name.startswith("sn-"):
            raise _Dynamic
        if _INTEGER.fullmatch(name):
            if not _LOW <= int(name) <= _HIGH:
                raise _Dynamic
        elif not (name == "my-player-number" or name in literal
                  or name in constants and not name.lstrip("+-").isdecimal()):
            raise _Dynamic
        n = f.num(raw)
        if type(n) is not int or not _LOW <= n <= _HIGH:
            raise _Dynamic
        return n

    def goal(raw):
        n = number(raw)
        if not 1 <= n <= 16000:
            raise _Dynamic
        return n

    def strategic(raw):
        if f.resolve(raw) in ("focus-player", "target-player"):
            raise _Dynamic
        n = number(raw)
        if not 0 <= n <= 511:
            raise _Dynamic
        return n

    readers = {"c": number, "g": goal, "s": strategic}

    def operand(spec, raw):
        mode = spec.partition(":")[0] if ":" in spec else "c"
        read = readers.get(mode)
        if read is None:
            raise _Dynamic
        return mode, read(raw)

    def decode(row):
        op, *a = row
        if op in ("do-nothing", "disable-self") and not a:
            return (_disable if op == "disable-self" else _nothing), row
        if op == "set-goal" and len(a) == 2:
            return _set_goal, row, goal(a[0]), number(a[1])
        if op == "set-strategic-number" and len(a) == 2:
            return _set_strategic, row, strategic(a[0]), number(a[1])
        if op in ("up-modify-goal", "up-modify-sn", "up-modify-flag") and len(a) == 3:
            sn = op == "up-modify-sn"
            key = strategic(a[0]) if sn else goal(a[0])
            sign = a[1].split(":")[-1]
            operate = (_FLAGS if op == "up-modify-flag" else _OPERATIONS).get(sign)
            if operate is None:
                raise _Dynamic
            mode, value = operand(a[1], a[2])
            divides = sign in _DIVIDES
            if mode == "c" and divides and value == 0:
                raise _Dynamic
            if mode == "c" and not sn:
                return _modify_goal, row, op, key, operate, value
            return _modify, row, op, sn, key, operate, divides, mode, value
        if op == "up-jump-rule" and len(a) == 1:
            return _jump, row, op, "c", number(a[0])
        if op == "up-jump-direct" and len(a) == 2:
            return _jump, row, op, *operand(*a)
        if op == "up-get-indirect-goal" and len(a) == 3:
            return _get_indirect, row, *operand(*a[:2]), goal(a[2])
        if op == "up-set-indirect-goal" and len(a) == 4:
            return _set_indirect, row, *operand(*a[:2]), *operand(*a[2:])
        raise _Dynamic

    return decode


def decode_actions(frame, rules, literal):
    """Steps of every rule in source order, or None where all need the interpreter."""
    decode, known, plans = _decoder(frame, literal), {}, []
    for rule in rules:
        steps = []
        for row in rule.actions:
            step = known.get(row)
            if step is None:
                try:
                    step = decode(row)
                except _Dynamic:
                    step = _original, row
                known[row] = step
            steps.append(step)
        plans.append(tuple(steps) if any(s[0] is not _original for s in steps) else None)
    return tuple(plans)
