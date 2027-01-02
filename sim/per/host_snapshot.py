"""Direct, versioned state snapshots of a trusted PER/XS match.

host_restart stores commands and runs the whole match again. This module
stores the state itself. Restoring runs no scan, order or world step, for any
length of prefix. The file has only plain data. Scripts, rules, schedules and
catalogs always come from the fresh ScriptMatch supplied by the operator.

State layouts have no compatibility promise. A snapshot therefore names the
simulator sources that wrote it and is refused by any other version. A process
whose installed sources were updated can go on playing, but not save or load
snapshots. Keep a host_restart record when a match must outlive an update.
"""
from __future__ import annotations

from .. import (aid, arrival, attack_clock, auras, battlefield, bursts, civilizations, construction, endgame,
                exchange, fortifications, growth, harvest, incoming, islands, livestock, map as maps,
                model, navigation, objectives, passage, posture, projectiles, reach, relations, settlement, shelter,
                startup, systems, volley, wildlife)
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
from .host_restart import _tree, machine_digest, publish
from .host_trace import Trace
from .host_vm import Machine, State
from .language import ScriptError
from .worker_options import validate_worker_controller
from .xs_host import XS

SCHEMA = "sim.per.snapshot.v1"
CLASSES = graph.registry(
    (aid, arrival, attack_clock, auras, battlefield, bursts, civilizations, construction, endgame, exchange,
     fortifications, growth, harvest, incoming, islands, livestock, maps, model, navigation, objectives,
     passage, posture, projectiles, reach, relations, settlement, shelter, systems, volley, wildlife),
    (Spec, Tech, World, Receipt, Seat, Journal, HostController, _Policy, Trace, Machine, State, XS))
# Decoded rule tables hold operator functions. The next scan builds them again.
DERIVED = frozenset({("per.host_vm.Machine", "_predicates")})
_SESSION = {"world": "_world", "views": "_views", "log": "_log", "count": "_count", "last": "_last",
            "batches": "_batches", "native": "_native", "policies": "_policies"}


def engine_digest():
    """The version this process runs, provided that it is still the installed one."""
    require(startup.ENGINE is not None, "simulator sources could not be identified at startup")
    require(startup.installed() == startup.ENGINE,
            "simulator sources changed since this process started; snapshots need a new process")
    return startup.ENGINE


def named_inputs(seat, ai):
    """Trusted objects of one HostController that a state table refers to by name."""
    return {f"{seat}/script": ai.script, f"{seat}/symbols": ai.machine.resolved,
            f"{seat}/xs": ai.state.xs.library, f"{seat}/catalog": ai.catalog,
            f"{seat}/rules": ai.catalog.rules}


def _controller_settings(ai):
    """Inputs to future scans. Observations, pending orders and counters belong to the point."""
    return codec.digest(_tree((
        ai.seat.owner, ai.seat.ids, ai.seat.civ, ai.seed, sorted(ai.constants.items()), ai.taunts,
        ai.allow_approximate, ai.auto_gather, ai.shares_only, ai.batch_misses,
        ai.independent_rally, ai.script_groups, ai.detail, ai.trace, ai.budget, ai.machine.budget,
        ai.support.gather_access, ai.support.receipts, ai.support.book.get("script_board_after_arrival", False),
    )))


def named_content(ai):
    """What those names stand for. Catalog tables can be edited on a manual fork."""
    tables = dict(vars(ai.catalog))
    # Immutable and derived from the index that Catalog.digest covers.
    tables.pop("inventory")
    tables["rules"] = tables["rules"].fingerprint
    binding = ai.script.digest, ai.machine.resolved, tables
    if ai.support.remember_structures or ai.support.mobile_memory_s:
        binding = (*binding, ("siting", ai.support.remember_structures, ai.support.mobile_memory_s))
    if ai.support.book.get("script_board_after_arrival", False):
        binding = (*binding, "script_board_after_arrival")
    if ai.support.book.get("script_building_repair", False):
        binding = (*binding, "script_building_repair")
    if ai.support.book.get("script_local_deposit", False):
        binding = (*binding, "script_local_deposit")
    if ai.support.book.get("script_focus_zero_valid") is True:
        binding = (*binding, "script_focus_zero_valid")
    for key in ("script_farm_counts", "script_idle_farm_counts",
                "script_spent_farm_search", "script_farm_site_renewal", "script_lumber_builders",
                "script_priority_defaults", "script_gaia_counts", "script_explored_counts",
                "script_focus_zero_status", "script_enemy_population", "script_seen_unit_count"):
        if ai.support.book.get(key, False):
            binding = (*binding, key)
    if ai.support.book.get("script_gaia_counts"):
        binding = (*binding, ("gaia_limits", ai.gaia_limits))
    return binding


def controller_binding(ai, *, schedule=None):
    """Named content plus the actual execution policy for one admitted seat."""
    validate_worker_controller(ai, schedule=schedule)
    return (*named_content(ai), _controller_settings(ai))


def _inputs(match):
    """Objects that a snapshot refers to by name. They must match on both sides."""
    result = {"idle": _hold}
    result.update(match._game._world.rules.snapshot_items())
    for seat in match._scripts:
        policy = match._policy(seat)
        result.update({f"{seat}/schedule": policy.schedule, **named_inputs(seat, policy.ai)})
    return result


def _bindings(match):
    result = {"rules": match._game._world.rules.fingerprint}
    for seat in match._scripts:
        policy = match._policy(seat)
        binding = controller_binding(policy.ai, schedule=policy.schedule)
        result[str(seat)] = codec.digest(_tree((policy.schedule, *binding)))
    return result


def payload(match):
    if type(match) is not ScriptMatch:
        raise TypeError("expected a ScriptMatch")
    game = match._game
    state = {name: getattr(game, field) for name, field in _SESSION.items()}
    return dict(schema=SCHEMA, engine=engine_digest(), inputs=match._input_digest, bindings=_bindings(match),
                session=game.checksum, events=codec.digest(game._world.events),
                machines={str(k): machine_digest(match._policy(k).ai) for k in match._scripts},
                state=graph.dump(state, classes=CLASSES, inputs=_inputs(match), derived=DERIVED))


def dumps(match):
    return codec.document(payload(match), match._limits)


def save(match, path):
    """Create a new trusted-referee file. POSIX grants at most owner read/write.

    Windows access is governed by ACLs on the destination directory.
    """
    body = payload(match)
    raw = codec.document(body, match._limits)
    publish(path, raw, mode=0o600)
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
        state = graph.load(body["state"], classes=CLASSES, inputs=_inputs(live), derived=DERIVED)
        keys(state, *_SESSION)
        for name, field in _SESSION.items():
            setattr(game, field, state[name])
        _budget(game, live._limits)
        where = "result"
        # The header already matches the template. Check the decoded seats
        # against that same contract, including the schedule used for future scans.
        require(_bindings(live) == body["bindings"], "snapshot controller settings differ from template")
        # Recompute digests from the rebuilt objects. The recorded log is not executed.
        world = game._world
        fresh_w = template._game._world.systems.wildlife if template._game._world.systems is not None else None
        restored_w = world.systems.wildlife if world.systems is not None else None
        require((fresh_w is None) == (restored_w is None), "snapshot wildlife presence differs from template")
        if restored_w is not None:
            require(
                restored_w.config == fresh_w.config
                and restored_w.provenance == fresh_w.provenance
                and restored_w.release_verified == fresh_w.release_verified
                and restored_w.opening_verified == fresh_w.opening_verified
                and restored_w.verified == fresh_w.verified,
                "snapshot wildlife configuration differs from template",
            )
            restored_w.verify_rules(world.rules)
            restored_w.audit(world)
            require(
                restored_w.release_verified == fresh_w.release_verified
                and restored_w.opening_verified == fresh_w.opening_verified
                and restored_w.verified == fresh_w.verified,
                "snapshot wildlife verification state differs from template",
            )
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
