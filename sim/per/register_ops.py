"""Numeric semantics for PER operands, independent of the world."""
import operator

from .language import ScriptError

_TESTS = {"==": operator.eq, "!=": operator.ne, "<": operator.lt, "<=": operator.le,
          ">": operator.gt, ">=": operator.ge}
_MATH = {"=": lambda a, b: b, "neg": lambda a, b: -b, "+": operator.add,
         "-": operator.sub, "*": operator.mul, "max": max, "min": min}


def signed(value):
    return ((value + 2**31) & 0xffffffff) - 2**31


def _div(a, b, nearest=False):
    if not b:
        raise ScriptError("PER zero divisor")
    q, r = divmod(abs(a), abs(b))
    if nearest and r*2 >= abs(b):
        q += 1
    return -q if (a < 0) != (b < 0) else q


def math32(a, op, b):
    if op in _MATH:
        result = _MATH[op](a, b)
    elif op in ("/", "z/"):
        result = _div(a, b, op == "/")
    elif op == "mod":
        result = a - b * _div(a, b)
    elif op == "%*":
        result = _div(a * b, 100)
    elif op == "%/":
        result = _div(a * 100, b)
    else:
        raise ScriptError(f"unknown PER arithmetic {op!r}")
    return signed(result)


def compare(a, op, b):
    if op not in _TESTS:
        raise ScriptError(f"unknown comparison {op!r}")
    return _TESTS[op](a, b)


def flag32(a, op, mask):
    if op not in ("+", "-"):
        raise ScriptError(f"unknown flag operation {op!r}")
    return signed(a | mask if op == "+" else a & ~mask)


def flag_test(a, op, mask):
    if op not in ("==", "!="):
        raise ScriptError(f"unknown flag comparison {op!r}")
    return (signed(a & mask) == mask) == (op == "==")
