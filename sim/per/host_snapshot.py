"""Direct, versioned state snapshots of a trusted PER/XS match.

host_restart stores commands and runs the whole match again. This module
stores the state itself. Restoring runs no scan, order or world step, for any
length of prefix. The file has only plain data. Scripts, rules, schedules and
catalogs always come from the fresh ScriptMatch supplied by the operator.

State layouts have no compatibility promise. A snapshot therefore names the
simulator sources that wrote it and is refused by any other version. Keep a
host_restart record when a match must outlive an update.
"""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from importlib.resources import files
import os
from pathlib import Path

from .. import (aid, arrival, attack_clock, auras, battlefield, civilizations, construction, endgame,
                exchange, fortifications, growth, harvest, incoming, islands, livestock, map as maps,
                model, objectives, passage, posture, projectiles, relations, settlement, shelter,
                systems, volley)
from ..rules import Spec, Tech
from ..session import codec, graph
from ..session.codec import ReplayError, keys, require
from ..session.core import _checkpoint
from ..session.orders import Receipt
from ..world import World
from .bindings import Seat
from .host_accounting import Journal
from .host_controller import HostController
from .host_match import ScriptMatch, _hold, _Policy
from .host_restart import _tree, machine_digest
from .host_trace import Trace
from .host_vm import Machine, State
from .language import ScriptError
from .xs_host import XS

SCHEMA = "sim.per.snapshot.v1"
_CLASSES = graph.registry(
    (aid, arrival, attack_clock, auras, battlefield, civilizations, construction, endgame, exchange,
     fortifications, growth, harvest, incoming, islands, livestock, maps, model, objectives, passage,
     posture, projectiles, relations, settlement, shelter, systems, volley),
    (Spec, Tech, World, Receipt, Seat, Journal, HostController, _Policy, Trace, Machine, State, XS))
# Decoded rule tables hold operator functions. The next scan builds them again.
_DERIVED = frozenset({("per.host_vm.Machine", "_predicates")})
_SESSION = {"world": "_world", "views": "_views", "log": "_log", "count": "_count", "last": "_last",
            "batches": "_batches", "native": "_native", "policies": "_policies"}


@lru_cache(maxsize=1)
def engine_digest():
    """Identify the installed simulator sources, independent of path and line endings."""
    root = files(__package__.partition(".")[0])
    result = sha256()
    for folder in ("", "native", "per", "session"):
        base = root.joinpath(folder) if folder else root
        for item in sorted(base.iterdir(), key=lambda p: p.name) if base.is_dir() else ():
            if item.name.endswith(".py"):
                raw = item.read_bytes().replace(b"\r\n", b"\n")
                result.update(f"{folder}/{item.name}:{len(raw)}\n".encode()+raw)
    return result.hexdigest()


def _inputs(match):
    """Objects that a snapshot refers to by name. They must match on both sides."""
    result = {"idle": _hold, "rules": match._game._world.rules}
    for seat in match._scripts:
        policy = match._policy(seat)
        ai = policy.ai
        result.update({f"{seat}/schedule": policy.schedule, f"{seat}/script": ai.script,
                       f"{seat}/symbols": ai.machine.resolved, f"{seat}/xs": ai.state.xs.library,
                       f"{seat}/catalog": ai.catalog, f"{seat}/rules": ai.catalog.rules})
    return result


def _bindings(match):
    """Content of the named inputs. Catalog tables can be edited on a manual fork."""
    result = {"rules": match._game._world.rules.fingerprint}
    for seat in match._scripts:
        policy = match._policy(seat)
        ai, tables = policy.ai, dict(vars(policy.ai.catalog))
        # Immutable and derived from the index that Catalog.digest covers.
        tables.pop("inventory")
        tables["rules"] = tables["rules"].fingerprint
        result[str(seat)] = codec.digest(_tree((
            policy.schedule, ai.script.digest, ai.machine.resolved, tables)))
    return result


def payload(match):
    if type(match) is not ScriptMatch:
        raise TypeError("expected a ScriptMatch")
    game = match._game
    state = {name: getattr(game, field) for name, field in _SESSION.items()}
    return dict(schema=SCHEMA, engine=engine_digest(), inputs=match._input_digest, bindings=_bindings(match),
                session=game.checksum, events=codec.digest(game._world.events),
                machines={str(k): machine_digest(match._policy(k).ai) for k in match._scripts},
                state=graph.dump(state, classes=_CLASSES, inputs=_inputs(match), derived=_DERIVED))


def dumps(match):
    return codec.document(payload(match), match._limits)


def save(match, path):
    """Create a new trusted-referee file. POSIX grants at most owner read/write.

    Windows access is governed by ACLs on the destination directory.
    """
    body = payload(match)
    raw = codec.document(body, match._limits)
    # Set creation mode atomically. chmod after open would expose hidden state
    # during the write; "xb" also supplies exclusive create/no overwrite.
    with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
        stream.write(raw)
    return codec.digest(body)


def _budget(game, limits):
    world = game._world
    require(len(game._log) <= limits.frames and world.tick <= limits.ticks
            and 0 <= game._count <= limits.orders
            and len(world.units) + len(world.nodes) + len(world.players) <= limits.entities,
            "snapshot exceeds the session budget")


def _restore(template, envelope, expected):
    if type(template) is not ScriptMatch:
        raise TypeError("expected a ScriptMatch")
    if template.turn.index != 0:
        raise ValueError("a snapshot requires a fresh ScriptMatch")
    where = "header"
    try:
        keys(envelope, "payload", "sha256")
        body = envelope["payload"]
        require(type(body) is dict and body.get("schema") == SCHEMA, "unsupported snapshot version")
        signature = codec.digest(body)
        require(signature == envelope["sha256"], "snapshot digest mismatch")
        require(expected is None or expected == signature, "unexpected snapshot digest")
        keys(body, "schema", "engine", "inputs", "bindings", "session", "events",
             "machines", "state")
        require(body["engine"] == engine_digest(), "snapshot was written by another simulator version")
        require(body["inputs"] == template._input_digest and body["bindings"] == _bindings(template),
                "snapshot does not match these scripts or this scenario")
        where = "state"
        # The caller's template stays untouched. Named inputs come from a private copy.
        live = template.fork()
        game = live._game
        state = graph.load(body["state"], classes=_CLASSES, inputs=_inputs(live), derived=_DERIVED)
        keys(state, *_SESSION)
        for name, field in _SESSION.items():
            setattr(game, field, state[name])
        _budget(game, live._limits)
        where = "result"
        # Recompute digests from the rebuilt objects. The recorded log is not executed.
        world = game._world
        recorded = game._log[-1]["checkpoint"] if game._log else game._initial
        current = _checkpoint(world, game._views, world.events)
        # A recorded frame only covers its own events. The snapshot has a digest of all.
        require(all(current[k] == recorded[k] for k in ("tick", "state", "observations"))
                and current["events"] == body["events"], "world or observations differ from the recording")
        require(game.checksum == body["session"], "recording differs from the snapshot")
        require({str(k): machine_digest(live._policy(k).ai) for k in live._scripts} == body["machines"],
                "script states differ from the snapshot")
        return live
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, ScriptError,
            ArithmeticError, AssertionError, RecursionError) as exc:
        raise ReplayError(f"{where}: {exc}") from exc


def loads(template, raw, *, expected=None):
    return _restore(template, codec.decode(raw, template._limits), expected)


def load(template, path, *, expected=None):
    return _restore(template, codec.read(path, template._limits), expected)
