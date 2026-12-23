"""Internal plain-data encoding for trusted referee snapshots.

The result is a table of JSON rows in dependency order. A row may only refer
to earlier rows, so shared references survive and cycles are refused. Classes
come from a closed registry owned by the caller. Restoring fills attributes
without importing classes named by the file. This codec does not validate every
class invariant or field type and is not an entry point for untrusted files.

Trusted inputs such as rules or compiled scripts are written as names. The
reader supplies its own objects for those names. Anything not covered here is
an error on writing, never a silent default on reading.
"""
from __future__ import annotations

from collections import Counter, deque
from fractions import Fraction
from gc import get_referents
from math import isfinite
from random import Random
from types import MappingProxyType, MemberDescriptorType

from .codec import require

_SCALARS = (int, str, bool, type(None))
_SEQUENCES = {list: "list", tuple: "tuple"}
_SETS = {set: "set", frozenset: "frozenset"}
_MAPS = {dict: "dict", Counter: "counter"}
_KINDS = {name: cls for table in (_SEQUENCES, _SETS, _MAPS) for cls, name in table.items()}


def registry(modules, classes=()):
    """Name state classes explicitly. Only classes defined in these modules count."""
    found = list(classes)
    for module in modules:
        found.extend(c for c in vars(module).values() if isinstance(c, type)
                     and c.__module__ == module.__name__ and not issubclass(c, BaseException))
    result = {c.__module__.partition(".")[2]+"."+c.__qualname__: c for c in found}
    if len(result) != len(set(found)):
        raise ValueError("ambiguous state class")
    return result


def _slots(cls):
    names = []
    for base in cls.__mro__:
        own = base.__dict__.get("__slots__", ())
        names.extend((own,) if isinstance(own, str) else own)
    return [n for n in names if n not in ("__dict__", "__weakref__")]


def _plain(value):
    """Set elements need an order that does not depend on string hashing."""
    return type(value) in (*_SCALARS, float) or type(value) is tuple and all(map(_plain, value))


class _Writer:
    def __init__(self, classes, inputs, derived):
        self.names = {cls: name for name, cls in classes.items()}
        self.slots = {cls: _slots(cls) for cls in self.names}
        self.inputs = {id(value): name for name, value in reversed(inputs.items())}
        self.derived = derived
        self.rows, self.known, self.equal = [], {}, {}

    def value(self, value):
        cls = type(value)
        if cls in _SCALARS:
            return value
        if cls is float:
            require(isfinite(value), "state has a nonfinite number")
            return value
        row = self.known.get(id(value))
        if row is None:
            row = self.known[id(value)] = self.add(value, cls)
        elif row < 0:
            require(False, f"state has a cycle at {cls.__name__}")
        return [row]

    def add(self, value, cls):
        name = self.inputs.get(id(value))
        if name is not None:
            return self.append(["input", name])
        self.known[id(value)] = -1
        if cls in _SEQUENCES:
            row = [_SEQUENCES[cls], [self.value(v) for v in value]]
            return self.append(row, share=cls is tuple)
        if cls is MappingProxyType:
            # A proxy is a live view, not an immutable copy. No public mappingproxy
            # method gives the backing object; on interpreters that do not expose
            # one supported mapping to GC, refuse instead of silently flattening it.
            refs = get_referents(value)
            require(len(refs) == 1 and type(refs[0]) in (dict, Counter, MappingProxyType),
                    "cannot preserve state mapping view")
            return self.append(["mappingview", self.value(refs[0])])
        if cls in _MAPS:
            items = []
            for key, item in value.items():
                items += self.value(key), self.value(item)
            return self.append([_MAPS[cls], items])
        if cls in _SETS:
            require(all(map(_plain, value)), "state has a set of unsupported values")
            row = [_SETS[cls], [self.value(v) for v in sorted(value, key=repr)]]
            return self.append(row, share=cls is frozenset)
        if cls is deque:
            return self.append(["deque", value.maxlen, [self.value(v) for v in value]])
        if cls in (bytes, bytearray):
            return self.append([cls.__name__, value.hex()])
        if cls is Fraction:
            return self.append(["fraction", value.numerator, value.denominator], share=True)
        if cls is Random:
            version, words, gauss = value.getstate()
            return self.append(["random", version, list(words), gauss])
        name = self.names.get(cls)
        require(name is not None, f"state has an unsupported {cls.__module__}.{cls.__qualname__}")
        if issubclass(cls, tuple):
            return self.append(["named", name, [self.value(v) for v in value]], share=True)
        slots = self.slots[cls]
        fields = [n for n in (*slots, *getattr(value, "__dict__", ())) if (name, n) not in self.derived]
        return self.append(["object", name, fields, [self.value(getattr(value, n)) for n in fields]])

    def append(self, row, *, share=False):
        if share:
            # Equal immutable values need one row. Text tells 1, 1.0 and True apart.
            key = repr(row)
            if key in self.equal:
                return self.equal[key]
            self.equal[key] = len(self.rows)
        self.rows.append(row)
        return len(self.rows)-1


def dump(value, *, classes, inputs, derived=frozenset()):
    """Return a table of rows and the entry that stands for value.

    inputs maps names to trusted objects, matched by identity. derived lists
    (class name, field) pairs that are caches. They are restored as None.
    """
    writer = _Writer(classes, inputs, derived)
    root = writer.value(value)
    return dict(root=root, rows=writer.rows)


class _Reader:
    def __init__(self, classes, inputs, derived):
        self.classes, self.inputs, self.derived = classes, inputs, derived
        self.slots = {cls: _slots(cls) for cls in classes.values()}
        self.done = []

    def value(self, raw):
        if type(raw) is not list:
            require(type(raw) in _SCALARS or type(raw) is float, "invalid state value")
            return raw
        require(len(raw) == 1 and type(raw[0]) is int and 0 <= raw[0] < len(self.done),
                "invalid state reference")
        return self.done[raw[0]]

    def values(self, raw):
        require(type(raw) is list, "expected state values")
        return [self.value(v) for v in raw]

    def row(self, row):
        require(type(row) is list and len(row) > 1 and type(row[0]) is str, "invalid state row")
        kind, *rest = row
        if kind in _KINDS:
            require(len(rest) == 1, "invalid state container")
            cls, items = _KINDS[kind], self.values(rest[0])
            if cls in _SEQUENCES:
                return items if cls is list else tuple(items)
            if cls in _SETS:
                result = cls(items)
                require(len(result) == len(items), "duplicate state element")
                return result
            require(len(items) % 2 == 0, "invalid state mapping")
            pairs = dict(zip(items[::2], items[1::2]))
            require(len(pairs) * 2 == len(items), "duplicate state key")
            return pairs if cls is dict else cls(pairs)
        if kind == "mappingview":
            require(len(rest) == 1, "invalid state mapping view")
            backing = self.value(rest[0])
            require(type(backing) in (dict, Counter, MappingProxyType), "invalid state mapping view")
            return MappingProxyType(backing)
        if kind == "input":
            require(len(rest) == 1 and type(rest[0]) is str and rest[0] in self.inputs,
                    "unknown trusted input")
            return self.inputs[rest[0]]
        if kind == "deque":
            size, items = rest
            require(size is None or type(size) is int and size >= 0, "invalid state queue")
            items = self.values(items)
            require(size is None or len(items) <= size, "state queue is too long")
            return deque(items, size)
        if kind in ("bytes", "bytearray"):
            return (bytes if kind == "bytes" else bytearray).fromhex(*rest)
        if kind == "fraction":
            top, bottom = rest
            require(type(top) is int and type(bottom) is int and bottom > 0, "invalid state fraction")
            return Fraction(top, bottom)
        if kind == "random":
            version, words, gauss = rest
            require(type(words) is list and all(type(n) is int for n in words), "invalid random state")
            result = Random(0)
            result.setstate((version, tuple(words), gauss))
            return result
        require(kind in ("object", "named") and type(rest[0]) is str and rest[0] in self.classes,
                "unsupported state class")
        name, cls = rest[0], self.classes[rest[0]]
        if kind == "named":
            _, items = rest
            items = self.values(items)
            require(issubclass(cls, tuple) and len(items) == len(cls._fields), "invalid named tuple")
            return tuple.__new__(cls, items)
        _, fields, items = rest
        items = self.values(items)
        require(not issubclass(cls, tuple) and type(fields) is list and len(fields) == len(items)
                and all(type(n) is str for n in fields) and len(set(fields)) == len(fields),
                "invalid state object")
        missing = [n for owner, n in self.derived if owner == name]
        slots = set(self.slots[cls])
        require(slots <= {*fields, *missing}, f"incomplete state for {name}")
        result = object.__new__(cls)
        for field, item in zip((*fields, *missing), (*items, *(None for _ in missing)), strict=True):
            # Slots are plain storage. Never write through a property or a method name.
            known = getattr(cls, field, None)
            if field in slots:
                require(type(known) is MemberDescriptorType, f"invalid field for {name}")
                known.__set__(result, item)
            else:
                require(hasattr(result, "__dict__") and field.isidentifier() and not field.startswith("__")
                        and not callable(known) and not hasattr(type(known), "__set__"),
                        f"invalid field for {name}")
                result.__dict__[field] = item
        return result


def load(data, *, classes, inputs, derived=frozenset()):
    """Rebuild a private object graph, without publishing it before the last row."""
    require(type(data) is dict and set(data) == {"root", "rows"} and type(data["rows"]) is list,
            "expected a state table")
    reader = _Reader(classes, inputs, derived)
    for row in data["rows"]:
        reader.done.append(reader.row(row))
    return reader.value(data["root"])
