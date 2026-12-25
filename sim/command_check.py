"""Compare Rust command execution with the Python reference. Only pass a trusted, local library.

Short public fixtures: directed legal and illegal orders for every reason, seeded random
batches, built-in controllers, PER+XS seats and resumed sessions. Receipts, events and the
world checksum are compared after every batch. The JSON report lists actual Rust calls,
the coverage matrix and every order that ran in Python. It is not a performance test.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, python_version, system
from random import Random

from . import native_check
from .map import Grid
from .match import Match, openings, setup
from .model import Order, Slot, Tribute
from .native.command import ACTIONS, REASONS, current, use_commands
from .rules import digest
from .session import Session
from .world import World

SCHEMA = "sim.command-check.v1"
MODULES = {
    "construction": {"independent_rally": True}, "endgame": {}, "exchange": {}, "relations": {},
    "harvest": {"farm_sources": {"farm": "farm"}}, "posture": {}, "shelter": {},
}
VARIANTS = {"plain": (None, None), "modules": (MODULES, None),
            "priority": (None, {1: 2, 2: 1, 3: 0})}    # systems, order origins
GROUPS = (*VARIANTS, "matches", "scripts")
PER = """
(include "seat")
#load-if-defined UP-PLAYER-2
(defrule (true) => (set-goal 50 20) (disable-self))
#else
(defrule (true) => (set-goal 50 10) (disable-self))
#end-if
(defrule (true) => (xs-script-call "Count"))
(defrule (can-train villager) => (train villager))
(defrule (goal 51 14) (can-build house) => (build house))
(defrule (can-build barracks) => (build barracks))
(defrule (can-train militiaman-line) => (train militiaman-line))
(defrule (true) => (set-strategic-number sn-food-gatherer-percentage 60)
    (set-strategic-number sn-wood-gatherer-percentage 40) (disable-self))
"""
XS = """
int value = 0;
int history = -1;
void Count() {
    if (history == -1) { history = xsArrayCreateInt(2, 0, "count"); }
    value = value + 1;
    xsArraySetInt(history, 1, value);
    xsSetGoal(51, xsGetGoal(50) + xsArrayGetInt(history, 1));
}
"""


def _order(actor, verb, target=0, point=None, item=""):
    return Order(actor, verb, target, point, item)


def legal_world(systems=None, origins=None):
    """Three seats, 1 and 3 on one team, with land, a shore and every kind of command target."""
    grid = Grid(["." * 40] * 13 + ["~" * 40] * 10)
    w = World(grid, [Slot(1, 1, (3000, 3000, 3000, 3000), 3), Slot(2, 2, (400, 400, 100, 100), 2),
                     Slot(3, 1, (100, 100, 0, 0), 1)],
              systems=deepcopy(systems), hz=2, seed=5, order_origins=origins)
    names = {}
    for name, owner, kind, pos in (
            ("tc", 1, "town_center", (6, 6)), ("mill", 1, "mill", (3, 11)),
            ("barracks", 1, "barracks", (13.5, 2.5)), ("barracks2", 1, "barracks", (17.5, 2.5)),
            ("farm", 1, "farm", (10, 10)), ("dock", 1, "dock", (5.5, 14.5)),
            ("house", 1, "house", (21, 2)), ("house2", 1, "house", (24, 2)), ("house3", 1, "house", (27, 2)),
            ("v1", 1, "villager", (11.5, 7.5)), ("v2", 1, "villager", (12.5, 8.5)),
            ("v3", 1, "villager", (13.5, 11.5)), ("v4", 1, "villager", (14.5, 11.5)),
            ("v5", 1, "villager", (24.5, 12.5)), ("archer", 1, "archer", (20.5, 8.5)), ("militia", 1, "militia", (21.5, 9.5)),
            ("ferry", 1, "transport", (12.5, 14.5)), ("boat", 1, "fishing_ship", (14.5, 16.5)),
            ("enemy_tc", 2, "town_center", (36, 4)), ("enemy", 2, "militia", (23.5, 8.5)),
            ("enemy_ship", 2, "galley", (21.5, 14.5)), ("hidden", 2, "knight", (38.5, 11.5)),
            ("enemy_worker", 2, "villager", (17.5, 8.5)),
            ("ally", 3, "militia", (22.5, 6.5)), ("ally_worker", 3, "villager", (18.5, 10.5)),
            ("ally_barracks", 3, "barracks", (31.5, 2.5))):
        names[name] = w.spawn(owner, kind, pos)
        w.units[names[name]].hp = 5000.     # nobody may die before the last directed batch
    names["site"] = w.spawn(1, "house", (17, 7), hp=1, foundation=True)
    if w.construction:
        w.construction.register(w, names["site"], (0, 25, 0, 0))
    source = {"source": "forest"} if w.harvest and "forest" in w.harvest.sources else {}
    w.resource("wood", (15.5, 9.5), 100, **source)
    w.resource("food", (15.5, 16.5), 100, medium="water")
    w.units[names["ally_worker"]].cargo_kind, w.units[names["ally_worker"]].cargo = "wood", 5
    w.units[names["v4"]].cargo_kind, w.units[names["v4"]].cargo = "food", 5
    return w, names


def directed(w, n):
    """Yield ``(batch, expected)``. ``expected`` holds the reasons in receipt order."""
    o = _order

    def handle(name):
        return w.contact_id(1, n[name])

    def node(uid):
        return w.resource_handle(1, uid)

    def one(*rows):
        return {1: [row[0] for row in rows]}, [row[1] for row in rows]

    farm = w.units[n["farm"]].resource_id
    wood, fish = -1, -2
    yield one((o(n["v1"], "move", point=(12.5, 6.5)), "conflict"),
              (o(n["v1"], "gather", node(wood)), "conflict"),
              (o(n["v2"], "dance"), "unknown"),
              (o(n["enemy"], "idle"), "unavailable"),
              (o(999, "idle"), "unavailable"),
              (o(n["house"], "retire", 1), "invalid_retire"),
              (o(n["site"], "retire"), "use_cancel_build"),
              (o(n["tc"], "move", point=(9.5, 9.5)), "invalid_destination"),
              (o(n["archer"], "move", point=(90., 1.)), "invalid_destination"),
              (o(n["militia"], "assault"), "invalid_destination"))
    yield one((o(n["archer"], "attack", 77), "no_visible_enemy"),
              (o(n["militia"], "attack", handle("enemy_ship")), "incompatible_target"),
              (o(n["v1"], "attack", n["hidden"]), "no_visible_enemy"),
              (o(n["v2"], "attack", handle("ally")), "no_visible_enemy"),
              (o(n["house"], "attack", handle("enemy")), "no_visible_enemy"))
    yield one((o(n["archer"], "attack", handle("enemy")), ""),
              (o(n["militia"], "attack", handle("enemy")), ""),
              (o(n["v1"], "move", point=(12.5, 6.5)), ""),
              (o(n["v2"], "guard"), ""), (o(n["tc"], "guard"), ""))
    yield one((o(n["archer"], "attack", handle("enemy")), ""),
              (o(n["militia"], "assault", point=(20.5, 9.5)), ""),
              (o(n["v1"], "move", point=(12.5, 6.5)), ""), (o(n["v2"], "idle"), ""))
    yield one((o(n["tc"], "train", item="villager"), ""),
              (o(n["site"], "train", item="villager"), "queue_unavailable"),
              (o(n["mill"], "train", item="dragon"), "unknown_or_outdated_unit"),
              (o(n["house"], "train", item="house"), "unknown_or_outdated_unit"),
              (o(n["dock"], "train", item="militia"), "locked"),
              (o(n["barracks"], "train", item="pikeman"), "locked"),
              (o(n["barracks2"], "research", item="feudal"), "unknown_or_outdated_tech"),
              (o(n["farm"], "cancel"), "empty"))
    yield one((o(n["barracks"], "research", item="pikes"), ""),
              (o(n["barracks2"], "research", item="pikes"), "duplicate_tech"),
              (o(n["tc"], "research", item="nothing"), "unknown_or_outdated_tech"),
              (o(n["dock"], "research", item="fletching"), "locked"))
    # The cancelled job frees the technology and its price for a later order of the batch.
    yield one((o(n["barracks"], "cancel"), ""), (o(n["barracks2"], "research", item="pikes"), ""))
    for reason in ("", "", "", "", "queue_unavailable"):
        yield one((o(n["tc"], "train", item="villager"), reason))
    yield one((o(n["tc"], "cancel"), ""), (o(n["dock"], "train", item="fishing_ship"), ""))
    yield one((o(n["v1"], "gather", node(farm)), ""), (o(n["v2"], "gather", node(farm)), "field_busy"),
              (o(n["v3"], "gather", node(wood)), ""), (o(n["v4"], "gather", node(fish)), "unknown_resource"),
              (o(n["boat"], "gather", node(fish)), ""), (o(n["archer"], "gather", -99), "unknown_resource"))
    yield one((o(n["v1"], "drop"), "empty_load"), (o(n["v4"], "drop"), ""),
              (o(n["boat"], "drop", 3), "invalid_drop"), (o(n["v3"], "gather", node(wood)), ""))
    # v3 is gathering and keeps that order while it brings its load home.
    w.units[n["v3"]].cargo_kind, w.units[n["v3"]].cargo = "wood", 5
    yield ({3: [o(n["ally_worker"], "drop")], 1: [o(n["v4"], "drop"), o(n["v3"], "drop")]},
           ["", "", "no_depot"])
    yield one((o(n["v1"], "build", item="mill", point=(12, 10)), ""),
              (o(n["v2"], "build", item="house", point=(12, 10)), "occupied"),
              (o(n["v3"], "build", item="house", point=(13.5, 9)), "bad_alignment"),
              (o(n["v4"], "build", item="house", point=(30, 11)), "unseen_site"),
              (o(n["archer"], "build", item="house", point=(20, 11)), "locked"),
              (o(n["militia"], "build", item="house", point=(-4, 11)), "locked"))
    yield one((o(n["v5"], "build", item="dock", point=(24.5, 15.5)), "no_shore"),
              (o(n["v4"], "build", item="house", point=(17, 7)), "occupied"),
              (o(n["v2"], "finish", n["site"]), ""), (o(n["v1"], "finish", n["house"]), "not_building"),
              (o(n["archer"], "finish", n["enemy_tc"]), "unavailable"))
    yield one((o(n["archer"], "board", n["house"]), "cannot_board"), (o(n["militia"], "board", n["tc"]), ""),
              (o(n["v3"], "board", n["ferry"]), ""), (o(n["boat"], "board", n["ferry"]), "cannot_board"),
              (o(n["v1"], "renew", n["farm"]), "not_spent_site"),
              (o(n["ferry"], "unload", point=(12.5, 12.5)), "no_landing"))
    yield one((o(n["v1"], "gather", node(farm)), ""))
    if w.harvest:
        w.harvest._nodes[farm].decayed += w.nodes[farm].amount  # keep its ledger balanced
    w.nodes[farm].amount = 0
    w._dirty = True
    yield one((o(n["v1"], "gather", node(farm)), "spent_site"), (o(n["v2"], "renew", n["house"]), "not_spent_site"),
              (o(n["v4"], "renew", n["farm"]), "field_busy"))
    # The first order gives the field up, the second pays for it, the third comes too late.
    yield one((o(n["v1"], "idle"), ""), (o(n["v4"], "renew", n["farm"]), ""),
              (o(n["v5"], "renew", n["farm"]), "not_spent_site"))
    # Two seats want one site on one tick. The seat order decides, never the mapping order.
    site = o(n["ally_worker"], "build", item="house", point=(17, 11))
    rival = o(n["enemy_worker"], "build", item="house", point=(17, 11))
    yield {3: [site], 2: [rival]}, None
    poor = w.players[2].stock
    poor[:] = [60, 60, 0, 0]
    yield {2: [o(n["enemy_tc"], "train", item="villager"),
               o(n["enemy_worker"], "build", item="lumber_camp", point=(18, 5))]}, ["", "resources"]
    w.players[1].pop += 150
    yield one((o(n["dock"], "train", item="fishing_ship"), "population"))
    w.players[1].pop -= 150
    yield one((o(n["house"], "retire"), ""), (o(n["archer"], "idle"), ""),
              (o(n["v1"], "finish", n["house"]), "not_building"))


def odd_batches(n):
    """Input that the Rust arrays cannot carry, or that the reference refuses outright."""
    o = _order
    return ({1: [o(n["v1"], "attack", 1 << 70)]}, {1: [o(n["v1"], "gather", 1.0)]},
            {1: [o(n["v1"], "move", point=(float("nan"), 1.))]}, {1: [o(n["v1"], "move", point=(1., 2., 3.))]},
            {1: [o(n["v1"], "idle", point=(1 << 60, 1))]}, {1: [o(True, "idle")]},
            {1: [o(n["v1"], "finish", True)]}, {1: [o(n["v1"], None)]}, {1: []}, {},
            {1: [Tribute(n["tc"], "tribute", 3, None, "food", 5)] * 2},
            {1: ["move"]}, {9: []}, {1: [o(n["v1"], "move", point=5)]})


def random_batches(w, n, seed, count):
    """Mostly plausible orders, with wrong actors, targets, items and repeats mixed in."""
    r = Random(f"command-check/{seed}")
    verbs = ("idle", "move", "assault", "guard", "attack", "train", "research", "cancel", "gather",
             "drop", "build", "renew", "finish", "board", "unload", "stance", "patrol", "rally",
             "hold_inside", "repair", "trade", "buy", "dance", "cancel_job", "heal")
    items = {"train": ("villager", "militia", "pikeman", "spearman", "fishing_ship", "house"),
             "research": ("pikes", "forging", "feudal", "castle_age"), "buy": ("food", "wood"),
             "build": ("house", "farm", "mill", "dock", "barracks", "wall", "castle")}
    for _ in range(count):
        batch = {}
        for owner in r.sample((1, 2, 3), r.randint(1, 3)):
            own = [u.id for u in w.units.values() if u.owner == owner] or [1]
            others = list(w.players[owner].identities) or [1]
            rows = []
            for _ in range(r.randint(1, 9)):
                verb = r.choice(verbs)
                actor = r.choice(own) if r.random() < .95 else r.choice(list(w.units))
                u = w.units.get(actor)
                near = (u.x + r.randint(-5, 5), u.y + r.randint(-5, 5)) if u else (5., 5.)
                if verb == "build":
                    near = (float(round(near[0])), float(round(near[1])))
                target = {"attack": lambda: r.choice(others), "gather": lambda: -r.randint(1, 5),
                          "stance": lambda: r.randint(0, 4), "hold_inside": lambda: r.randint(-1, 1),
                          "trade": lambda: r.choice(others)}.get(verb, lambda: r.choice(own))()
                if verb in ("idle", "guard", "move", "assault", "drop", "cancel", "patrol", "buy", "train",
                            "research", "build") and r.random() < .95:
                    target = 0
                point = near if verb in ("move", "assault", "build", "patrol", "rally") else None
                rows.append(_order(actor, verb, target, point, r.choice(items.get(verb, ("",)))))
            batch[owner] = rows
        yield batch


def _attempt(issue, batch):
    try:
        return issue(batch), None
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        return None, (type(exc).__name__, str(exc))


def _serials(receipts):
    """The execution order that rows carry beside their three elements, see ``model.Row``."""
    return [r.serial for r in receipts or ()]


def lockstep(api, make, batches, *, steps=2, label=""):
    """Issue each batch in both engines and compare everything after it. Returns a row."""
    left, names = make()
    right, _ = make()
    source = batches(left, names)
    mirror = batches(right, names)
    trace, outcomes, count = sha256(), Counter(), 0
    for i, (item, twin) in enumerate(zip(source, mirror, strict=True)):
        batch, expected = item if isinstance(item, tuple) else (item, None)
        where, cursor = f"{label}[{i}]", len(left.events)
        if repr(item) != repr(twin):
            raise AssertionError(f"{where}: worlds diverged before the batch")
        reference = _attempt(left._issue, batch)
        actual = _attempt(lambda b: api.issue(right, b), batch)
        if reference != actual or _serials(reference[0]) != _serials(actual[0]):
            raise AssertionError(f"{where}: receipts differ: {reference} vs {actual}")
        if reference[1] is None and expected is not None and [r[2] for r in reference[0]] != expected:
            raise AssertionError(f"{where}: expected {expected}, got {reference[0]}")
        for step in range(steps + 1):
            if left.events[cursor:] != right.events[cursor:]:
                raise AssertionError(f"{where}: events differ after {step} ticks")
            state = left.checksum()
            if state != right.checksum():
                raise AssertionError(f"{where}: state differs after {step} ticks")
            if step < steps:
                left.step()
                right.step()
        outcomes.update(r[2] or "accepted" for r in reference[0] or ())
        trace.update(digest([state, reference]).encode("ascii"))
        count += 1
    return dict(batches=count, ticks=left.tick, outcomes=dict(sorted(outcomes.items())),
                trace=trace.hexdigest())


def controllers(path, seconds):
    """Built-in controllers, compared tick by tick including views, orders and receipts."""
    rows = []
    for name, game, combined, length in (
            ("battle", native_check.cases()["mixed"], None, min(seconds, 20)),
            ("duel", Match(strategies=("rush", "balanced")), False, seconds * 3),
            ("coast", Match(teams=(1, 1, 2), terrain="coast"), True, seconds)):
        options = {} if combined is None else native_check.inputs(combined)
        expected = list(native_check.checkpoints(game, 17, False, length, options))
        with use_commands(path) as api:
            actual = list(native_check.checkpoints(game, 17, False, length, options))
        for tick, (a, b) in enumerate(zip(expected, actual, strict=True)):
            if a != b:
                raise AssertionError(f"{name}, tick {tick}: {sorted(k for k in a if a[k] != b.get(k))} differ")
        rows.append((dict(case="controllers/" + name, ticks=len(actual) - 1,
                          final=actual[-1]["state"]), api))
    return rows


def scripts(path, seconds):
    """Two PER+XS seats, then a fork that changes engine halfway."""
    from .per.host_match import Package, Schedule, ScriptMatch
    from .per.sources import MappingSource

    package = Package(MappingSource({"self.per": PER.encode(), "seat.xs": XS.encode()}), "self.per")

    def make():
        return ScriptMatch(Match(), {1: package, 2: package},
                           schedule=Schedule(auto_gather=True, allow_approximate=True))

    ticks = seconds * Match().hz
    reference = make()
    reference.run(ticks)
    wire = reference._game.dumps()
    with use_commands(path) as api:
        native = make()
        native.run(ticks // 2)
        fork = native.fork()
        native.run(ticks)
    fork.run(ticks)     # Python finishes what Rust started
    if not native._game.dumps() == fork._game.dumps() == wire:
        raise AssertionError("script match changed after changing engine")
    if native.report() != reference.report():
        raise AssertionError("script reports differ")
    orders = Counter()
    for seat in (1, 2):
        row = reference._policy(seat).report()
        orders.update({"xs_calls": row["xs_calls"], "accepted": sum(row["accepted"].values()),
                       "rejected": sum(row["rejected"].values())})
    return dict(case="scripts/per-xs", ticks=ticks, orders=dict(orders),
                final=reference._game.checksum), api


def _script_seats():
    from .per.host_catalog import Catalog
    from .per.host_controller import for_match
    from .per.host_scenario import load_for_match
    from .per.sources import MappingSource

    game, catalog, book = Match(), Catalog(), openings()
    world, _ = setup(game, rules=catalog.rules, book=book, seed=17, trace=True)
    source = MappingSource({"self.per": PER.encode(), "seat.xs": XS.encode()})
    seats = {}
    for seat in world.players:
        program = load_for_match(source, "self.per", game, seat)
        seats[seat] = for_match(program, game, seat, catalog=catalog, seed=17, book=book,
                                auto_gather=True, allow_approximate=True)
    return world, seats


def _native_seats():
    return setup(Match(strategies=("rush", "balanced")), seed=17, trace=True)


def late(path, name, make, seconds):
    """Real controller orders, then the same orders again too late and from the wrong seat.

    The repeats make scripts and built-in controllers hit full queues, taken sites, empty
    stocks, conflicts and foreign actors with the orders that they really produce.
    """
    left, asked = make()
    right, twins = make()
    outcomes, issued = Counter(), 0
    with use_commands(path) as api:
        while left.time < seconds and left.outcome is None:
            batch = {}
            for seat in left.players:
                orders = tuple(asked[seat](left.observe(seat)))
                if orders != tuple(twins[seat](right.observe(seat))):
                    raise AssertionError(f"{name}, tick {left.tick}: seat {seat} decided differently")
                batch[seat] = orders
            swapped = {seat: batch[other] + batch[seat][:2] * 2
                       for seat, other in zip(batch, reversed(batch))}
            for i, orders in enumerate((batch, batch, swapped)):
                cursor = len(left.events)
                reference, actual = left._issue(orders), right.issue(orders)
                if (reference != actual or _serials(reference) != _serials(actual)
                        or left.events[cursor:] != right.events[cursor:]
                        or left.checksum() != right.checksum()):
                    raise AssertionError(f"{name}, tick {left.tick}: pass {i} differs")
                if i == 0:
                    for seats in (asked, twins):
                        for seat, policy in seats.items():
                            if hasattr(policy, "acknowledge"):
                                policy.acknowledge(left.tick, [r for r in reference if r[0] == seat])
                outcomes.update(r[2] or "accepted" for r in reference)
                issued += len(reference)
            for _ in range(left.hz):
                left.step()
                right.step()
    if left.checksum() != right.checksum() or not {"conflict", "unavailable"} <= set(outcomes):
        raise AssertionError(f"{name}: final state differs or nothing was rejected")
    return dict(case="late/" + name, ticks=left.tick, orders=issued, outcomes=dict(sorted(outcomes.items())),
                final=left.checksum()), api


def resume(path):
    """Python saves, Rust loads, forks and continues, Python verifies the recording."""
    game = Match(teams=(1, 1, 2), terrain="coast", limit_s=300)
    options = native_check.inputs(True)
    first = Session.match(game, seed=17, **options)
    for _ in range(8):
        first.step()
    wire = first.dumps()
    with use_commands(path) as api:
        second = Session.loads(wire)
        fork = second.fork()
        for _ in range(5):
            second.step()
            fork.step()
        saved = second.dumps()
        if saved != fork.dumps():
            raise AssertionError("fork diverged from original")
    for _ in range(5):
        first.step()
    if saved != first.dumps() or Session.loads(saved).dumps() != saved:
        raise AssertionError("session changed after changing engine")
    return dict(case="session/resume", ticks=first.tick, final=first.checksum), api


def _merge(total, report):
    for key, value in report.items():
        if isinstance(value, dict):
            _merge(total.setdefault(key, {}), value)
        elif key != "version":
            total[key] = total.get(key, 0) + value
    return total


def fixtures(path, name, *, seeds=2, count=40):
    """Directed, odd and random batches in one variant of the fixture world."""
    systems, origins = VARIANTS[name]

    def make():
        return legal_world(systems, origins)
    rows = []
    with use_commands(path) as api:
        rows.append((dict(case="directed/" + name, **lockstep(api, make, directed, label=name)), api))
    with use_commands(path) as api:
        rows.append((dict(case="odd/" + name, **lockstep(
            api, make, lambda w, n: odd_batches(n), steps=0, label="odd " + name)), api))
    for seed in range(seeds):
        with use_commands(path) as api:
            rows.append((dict(case=f"random/{name}/{seed}", **lockstep(
                api, make, lambda w, n: random_batches(w, n, seed, count),
                label=f"random {name} {seed}")), api))
    return rows


def check(path, *, groups=None, seconds=40, seeds=2, count=40):
    """Run the chosen groups. Each one is independent and can run in its own process."""
    if current() is not None:
        raise ValueError("run outside a native command context to get a Python baseline")
    groups = tuple(groups or GROUPS)
    rows, total = [], {}
    for group in groups:
        if group in VARIANTS:
            done = fixtures(path, group, seeds=seeds, count=count)
        elif group == "matches":
            done = [*controllers(path, seconds), late(path, "controllers", _native_seats, seconds)]
        else:
            done = [scripts(path, seconds), late(path, "per-xs", _script_seats, seconds), resume(path)]
        for row, api in done:
            report = api.report()
            if not report["calls"]["schedule"]:
                raise AssertionError(f"{row['case']} never reached the Rust command functions")
            rows.append(dict(row, calls=report["calls"]))
            _merge(total, report)
        if group in VARIANTS:
            decided = {reason for row, api in done for verb in api.report()["native"].values()
                       for reason in verb}
            if missing := sorted(set(REASONS[1:]) - decided):
                raise AssertionError(f"{group}: reasons never decided by Rust: {missing}")
            applied = {action for row, api in done for action in api.report()["transitions"]}
            if missing := sorted(set(ACTIONS[1:]) - applied):
                raise AssertionError(f"{group}: transitions never applied: {missing}")
    return dict(schema=SCHEMA, platform=system(), machine=machine(), python=python_version(),
                library_sha256=sha256(Path(path).read_bytes()).hexdigest(), groups=groups,
                cases=rows, coverage=total)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path, help="absolute path to your own release build")
    parser.add_argument("--group", action="append", choices=GROUPS,
                        help="repeat to select several; groups can run in parallel processes")
    parser.add_argument("--seconds", type=int, default=40, help="simulated seconds per match; the duel runs three times as long")
    parser.add_argument("--seeds", type=int, default=2, help="random worlds per variant")
    parser.add_argument("--batches", type=int, default=40, help="random batches per world")
    parser.add_argument("--output", type=Path, help="write a new JSON report")
    args = parser.parse_args(argv)
    if not args.library.is_absolute() or not args.library.is_file():
        parser.error("library must be an absolute path to a local file")
    if not 1 <= args.seconds <= 300 or min(args.seeds, args.batches) < 1:
        parser.error("invalid duration, seed count or batch count")
    if args.output and (args.output.exists() or args.output.is_symlink()):
        parser.error("output already exists")
    result = check(args.library, groups=args.group, seconds=args.seconds, seeds=args.seeds, count=args.batches)
    data = json.dumps(result, allow_nan=False, indent=2, sort_keys=True)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as out:
            out.write(data + "\n")
    else:
        print(data)


if __name__ == "__main__":
    main()
