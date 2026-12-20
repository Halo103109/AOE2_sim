"""Strict, insertion-order-preserving JSON. The envelope never resolves file names."""
from __future__ import annotations

from dataclasses import dataclass, fields
from hashlib import sha256
import json
from pathlib import Path

from ..rules import integer


class ReplayError(ValueError):
    """Invalid, incomplete or incompatible session data."""


@dataclass(frozen=True, slots=True)
class Limits:
    """Adjustable loading/work budgets, not gameplay parameters."""
    bytes: int = 128 * 1024 * 1024
    frames: int = 100_000
    ticks: int = 1_000_000
    orders: int = 2_000_000
    cells: int = 4_194_304
    entities: int = 32_768
    radius: int = 1024
    shots: int = 1024

    def __post_init__(self):
        for field in fields(self):
            integer(getattr(self, field.name), 1)

    def grid(self, width, height):
        if integer(width, 1) * integer(height, 1) > self.cells:
            raise ReplayError("map exceeds cell budget")


def require(condition, message):
    if not condition:
        raise ReplayError(message)


def keys(data, *names):
    require(type(data) is dict and set(data) == set(names), f"expected fields {names}")


def json_extra(value):
    if isinstance(value, frozenset):
        return sorted(value)
    raise TypeError(f"expected a JSON value, got {type(value).__name__}")


def encode(value):
    # Both the opening's depot order and a mod's technology order may be significant.
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
                      default=json_extra).encode("utf8")


def digest(value):
    return sha256(encode(value)).hexdigest()


def _unique(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate JSON field")
        result[key] = value
    return result


def decode(raw, limits):
    require(type(raw) in (bytes, str), "expected UTF-8 JSON data")
    try:
        if type(raw) is str:
            raw = raw.encode("utf8")
        require(len(raw) <= limits.bytes, "session exceeds byte budget")
        value = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
        # Reject NaN/Infinity, overflow such as 1e999 and unpaired surrogate characters.
        encode(value)
        return value
    except (ValueError, TypeError, RecursionError) as exc:
        raise ReplayError(f"invalid session JSON: {exc}") from exc


def read(path, limits):
    path = Path(path)
    require(path.is_file(), "expected a regular file")
    with path.open("rb") as stream:
        return decode(stream.read(limits.bytes + 1), limits)


def document(payload, limits):
    result = encode({"payload": payload, "sha256": digest(payload)}) + b"\n"
    require(len(result) <= limits.bytes, "session exceeds byte budget")
    return result


def unwrap(envelope, expected=None):
    keys(envelope, "payload", "sha256")
    body = envelope["payload"]
    signature = digest(body)
    require(signature == envelope["sha256"], "archive digest mismatch")
    require(expected is None or signature == expected, "unexpected archive digest")
    keys(body, "schema", "start", "initial", "frames", "external")
    require(body["schema"] == "sim.session.v1", "unsupported session schema")
    return body
