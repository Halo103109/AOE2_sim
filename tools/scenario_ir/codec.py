"""Canonical JSON, exact and content-only identities for scenario IR v1."""
from hashlib import sha256
import json

from ._structure import canonical, failure, plain
from .limits import DEFAULT_LIMITS
from .schema import ScenarioIRError
from .validation import require_valid


def _unique(pairs):
    out = {}
    for key, value in pairs:
        key.encode("utf-8")
        if key in out:
            raise failure("IR_JSON_DUPLICATE_KEY", "duplicate JSON key")
        out[key] = value
    return out


def _nonfinite(token):
    raise failure("IR_NUMBER_NONFINITE", "nonfinite number")


def _real(token):
    v = float(token)
    if not -float("inf") < v < float("inf"):
        _nonfinite(token)
    return v


def _depth(text, maximum):
    # Preflight nesting before allocating the decoded tree. Brackets inside
    # escaped JSON strings have no structural meaning.
    depth = 0
    quoted = escaped = False
    for c in text:
        if escaped:
            escaped = False
        elif quoted and c == "\\":
            escaped = True
        elif c == '"':
            quoted = not quoted
        elif not quoted:
            if c in "[{":
                depth += 1
                if depth > maximum + 1:
                    raise failure("IR_LIMIT_EXCEEDED", "nesting")
            elif c in "]}":
                depth -= 1


def loads(raw, *, limits=DEFAULT_LIMITS):
    if type(raw) not in (str, bytes):
        raise failure("IR_TYPE_INVALID", "expected bytes or string")
    try:
        if len(raw) > limits.max_bytes or (type(raw) is str and len(raw.encode("utf8")) > limits.max_bytes):
            raise failure("IR_LIMIT_EXCEEDED", "input bytes")
        text = raw if type(raw) is str else raw.decode("utf8")
        _depth(text, limits.max_depth)
        obj = json.loads(text, object_pairs_hook=_unique, parse_constant=_nonfinite, parse_float=_real)
    except ScenarioIRError:
        raise
    except UnicodeError:
        raise failure("IR_ENCODING_INVALID", "invalid UTF-8") from None
    except RecursionError:
        raise failure("IR_LIMIT_EXCEEDED", "nesting") from None
    except ValueError:
        raise failure("IR_JSON_INVALID", "invalid JSON") from None
    return require_valid(obj, limits=limits)


def from_dict(data, *, limits=DEFAULT_LIMITS):
    if type(data) is not dict:
        raise failure("IR_TYPE_INVALID", "expected a dictionary")
    return require_valid(data, limits=limits)


def to_dict(spec):
    return plain(require_valid(spec))


def dumps(spec):
    return canonical(to_dict(spec))


def scenario_digest(spec):
    return sha256(dumps(spec)).hexdigest()


def content_digest(spec):
    data = to_dict(spec)
    for key in ("family_id", "scenario_id", "variant_id", "parent_digest"):
        del data["identity"][key]
    return sha256(canonical(data)).hexdigest()
