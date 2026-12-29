"""Strict, bounded conversion for the declared JSON record types."""
from dataclasses import MISSING, dataclass, fields, is_dataclass
from functools import cache
import json
from math import isfinite
import re
from types import UnionType
from typing import Literal, get_args, get_origin

from .schema import MapSpec, OrderTarget, PlayerSpec, Record, ScenarioIRError, ScenarioSpec

IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,127}")
DIGEST = re.compile(r"[0-9a-f]{64}")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def plain(obj):
    if isinstance(obj, Record):
        return {f.name: plain(getattr(obj, f.name)) for f in fields(obj)
                if f.default is MISSING or getattr(obj, f.name) != f.default}
    if type(obj) is tuple:
        return [plain(v) for v in obj]
    return obj


@dataclass(frozen=True, slots=True, order=True)
class ValidationIssue(Record):
    code: str
    path: str
    message: str


@dataclass(frozen=True, slots=True)
class ValidationReport(Record):
    issues: tuple[ValidationIssue, ...]
    truncated: bool = False

    @property
    def ok(self):
        return not self.issues and not self.truncated


class ScenarioValidationError(ScenarioIRError):
    def __init__(self, report):
        self.report = report
        super().__init__(str(report.issues[:1]))


class Stop(Exception):
    pass


def pointer(path, key):
    return path + "/" + str(key).replace("~", "~0").replace("/", "~1")


def failure(code, message, *, path=""):
    return ScenarioValidationError(ValidationReport((ValidationIssue(code, path, message),),
                                                    code == "IR_LIMIT_EXCEEDED"))


@cache
def layout(cls):
    return {f.name: f for f in fields(cls)}


def integer(v):
    return type(v) is int and -(1 << 63) <= v < (1 << 63)


class Reader:
    def __init__(self, limits):
        self.limits = limits
        self.issues = []
        self.truncated = False
        self.payload_bytes = 0

    def add(self, path, message, code="IR_VALUE_INVALID"):
        if len(self.issues) >= self.limits.max_issues:
            self.truncated = True
            raise Stop
        self.issues.append(ValidationIssue(code, path, message))

    def report(self):
        return ValidationReport(tuple(sorted(self.issues, key=lambda row: (row.path, row.code, row.message))),
                                self.truncated)

    def stop(self, path, name):
        self.truncated = True
        self.add(path, name, "IR_LIMIT_EXCEEDED")
        raise Stop

    def _budget_record(self, cls, obj, path):
        lim = self.limits
        if cls is ScenarioSpec:
            sizes = {}
            for name, maximum in (("players", lim.max_players), ("entities", lim.max_entities),
                                  ("resources", lim.max_resources), ("areas", lim.max_areas),
                                  ("initial_orders", lim.max_orders), ("relations", lim.max_relations)):
                seq = obj.get(name)
                sizes[name] = len(seq) if type(seq) in (list, tuple) else 0
                if sizes[name] > maximum:
                    self.stop(pointer(path, name), name)
            if sizes["entities"] + sizes["resources"] > lim.max_total_objects:
                self.stop(path, "total objects")
        elif cls is MapSpec:
            w, h = obj.get("width"), obj.get("height")
            if integer(w) and integer(h) and w > 0 and h > 0 and w*h > lim.max_cells:
                self.stop(path, "cells")
            for name in ("terrain", "heights"):
                rows = obj.get(name)
                if type(rows) in (list, tuple):
                    if len(rows) > lim.max_cells:
                        self.stop(pointer(path, name), "rows")
                    n = 0
                    for row in rows:
                        if type(row) in (list, tuple):
                            n += len(row)
                        if n > lim.max_cells:
                            self.stop(pointer(path, name), "cells")
        elif cls is PlayerSpec:
            for name in ("techs", "disabled_techs", "disabled_units"):
                seq = obj.get(name)
                if type(seq) in (list, tuple) and len(seq) > lim.max_techs_per_player:
                    self.stop(pointer(path, name), name)

    def _record(self, cls, obj, path, typed, depth):
        spec = layout(cls)
        if typed:
            obj = {k: getattr(obj, k) for k in spec}
        self._budget_record(cls, obj, path)
        before = len(self.issues)
        if any(type(k) is not str for k in obj):
            self.add(path, "expected string keys", "IR_TYPE_INVALID")
            return
        for k in obj:
            if len(k) > self.limits.max_string_length:
                self.stop(path, "key length")
            try:
                k.encode("utf8")
            except UnicodeError:
                self.add(path, "invalid unicode key", "IR_ENCODING_INVALID")
                return
        for k in sorted(obj.keys() - spec.keys()):
            self.add(pointer(path, k), "unknown field", "IR_FIELD_UNKNOWN")
        if cls is OrderTarget and not typed:
            unused = "ref" if obj.get("kind") == "player" else "id"
            if unused in obj:
                self.add(pointer(path, unused), "unused target field", "IR_FIELD_UNKNOWN")
        args = {}
        for k, f in spec.items():
            child = pointer(path, k)
            if k not in obj:
                if f.default is MISSING:
                    self.add(child, "required field", "IR_FIELD_REQUIRED")
            else:
                args[k] = self.read(f.type, obj[k], child, typed, depth + 1)
        if len(self.issues) == before:
            return cls(**args)

    def read(self, kind, obj, path, typed, depth):
        if depth > self.limits.max_depth:
            self.stop(path, "nesting")
        if type(obj) is str and get_origin(kind) is not UnionType:
            if len(obj) > self.limits.max_string_length:
                self.stop(path, "string length")
            try:
                # Check a lower bound before normalizing shared Python subtrees
                # into a potentially much larger JSON tree.
                self.payload_bytes += len(obj.encode("utf8"))
                if self.payload_bytes > self.limits.max_bytes:
                    self.stop(path, "payload bytes")
            except UnicodeError:
                self.add(path, "invalid unicode", "IR_ENCODING_INVALID")
                return
        if type(obj) is float and not isfinite(obj):
            self.add(path, "nonfinite number", "IR_NUMBER_NONFINITE")
            return
        origin = get_origin(kind)
        if origin is UnionType:
            choices = get_args(kind)
            if type(None) in choices:
                if obj is None:
                    return
                return self.read(choices[0], obj, path, typed, depth)
            # TypeRef.value and terrain cells are str | int.
            return self.read(str if type(obj) is str else int, obj, path, typed, depth)
        if origin is Literal:
            if type(obj) is str:
                if obj not in get_args(kind):
                    self.add(path, "unsupported value")
                return obj
        elif kind is int and type(obj) is int:
            if not integer(obj):
                self.add(path, "integer outside signed 64-bit range")
            return obj
        elif kind is float and type(obj) in (float, int):
            try:
                v = float(obj)
            except OverflowError:
                self.add(path, "out of range", "IR_NUMBER_NONFINITE")
                return
            return v or 0.0
        elif kind in (str, bool) and type(obj) is kind:
            return obj
        elif origin is tuple and type(obj) is (tuple if typed else list):
            args = get_args(kind)
            if args[-1] is Ellipsis:
                return tuple(self.read(args[0], v, pointer(path, i), typed, depth+1)
                             for i, v in enumerate(obj))
            if len(obj) != len(args):
                self.add(path, "invalid tuple length")
                return
            return tuple(self.read(t, v, pointer(path, i), typed, depth+1)
                         for i, (t, v) in enumerate(zip(args, obj)))
        elif is_dataclass(kind) and type(obj) is (kind if typed else dict):
            return self._record(kind, obj, path, typed, depth)
        self.add(path, "invalid field type", "IR_TYPE_INVALID")
