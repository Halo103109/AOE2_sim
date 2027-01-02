"""Offline Standard-only diagnosis on separately pinned Build 188329 inputs.

Print aggregates only. Nothing here approves a host for training. A negative
control in another difficulty is never used as a participant or a fallback.
"""
from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter, defaultdict, deque
from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from unittest.mock import patch

from sim import converted
from sim.economy import audit
from sim.per.host import inspect, public_gaps
from sim.per.host_controller import SHARES
from sim.per.host_restart import machine_digest
from sim.per.host_services import Services
from sim.per.host_vm import Frame
from sim.per.language import ScriptError
from sim.per.sources import Archive, MappingSource
from sim.rules import digest
from sim.session import codec
from sim.studio.imports import Discovery
from sim.studio.packages import LocalAI
from tools.behavior_profile import build_research, freeze_research, restore_research, validate_research

SEATS = (1, 2)
TICKS = 360
SCHEMA = "sim.standard.probe.v1"


class CheckFailed(ValueError):
    """Only fixed labels, seat numbers and ticks may be included."""


def require(ok, label):
    if not ok:
        raise CheckFailed(label)


def pin(expected, actual, label):
    require(isinstance(expected, str) and re.fullmatch("[a-f0-9]{64}", expected)
            and expected == actual, label)


def inputs():
    """Use private inputs without extracting a ZIP, editing scripts or copying a live registry."""
    pair = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
    require(converted.DEFAULT_BUILD == 188329, "conversion build")
    archive = Archive(Path(os.environ["AOE2_STANDARD_ZIP"]), sha256=os.environ["EXPECTED_STANDARD_ZIP"])
    require(len(archive.keys) == 28, "source inventory")
    files = {name: archive.read(name) for name in archive.keys.values()}
    tree = digest({name: sha256(value).hexdigest() for name, value in files.items()})
    pin(os.environ["EXPECTED_STANDARD_TREE"], tree, "source tree")
    found = Discovery(files)
    require(found.entry and found.entry.lower().endswith(".per2"), "single entry")
    roots = found.roots(found.entry)
    require(not roots["missing"] and roots["xs_root"] is not None, "dependency roots")
    catalog, labels = converted.script_catalog(pair)
    ai = LocalAI("Standard", MappingSource(files), found.entry, per_root=roots["per_root"],
                 xs_root=roots["xs_root"], catalog=catalog, playable=tuple(labels))
    return pair, ai, tree


def opening(pair, ai, *, diagnostic, reactions, control=False, age=1, priorities=False, gaia_counts=False):
    seat = dict(ai="p", civ="franks", age=age, difficulty="moderate" if control else "standard")
    cfg = dict(mode="match", limit_s=5400, seed=771, terrain="open", spacing=36, cap=100,
               wildlife=False, seats=[seat.copy(), seat.copy()])
    # LocalAI with approximate=True and gather=False means script-directed
    # SHARES. The strict policy has neither approximations nor worker help.
    package = replace(ai, approximate=diagnostic, gather=False)
    require(package.labor == (SHARES if diagnostic else False), "labor policy")
    return build_research(cfg, pair, scripts={"p": package}, variant="baseline", trace=True,
                          posture=reactions, reactions=reactions, script_groups=priorities,
                          script_priority_defaults=priorities, script_gaia_counts=gaia_counts)


def identity(target, control, tree):
    verified = validate_research(target)
    other = validate_research(control)
    require(verified["opening"] == other["opening"], "control opening")
    seats = []
    for k in SEATS:
        a, b = (game.s.controllers[k] for game in (target, control))
        for c, symbol in ((a, "difficulty-easy"), (b, "difficulty-moderate")):
            require({s for s in c.script.defines if s.startswith("difficulty-")} == {symbol}
                    and f"up-player-{k}" in c.script.defines and c.script.includes, "seat expansion")
        require(a.script.digest != b.script.digest and a.script.rules != b.script.rules
                and a.script.defines ^ b.script.defines == {"difficulty-easy", "difficulty-moderate"},
                "independent Moderate control")
        seats.append(dict(seat=k, program=a.script.digest, defines=digest(sorted(a.script.defines)),
                          moderate=b.script.digest, catalog=a.catalog.digest,
                          rules=len(a.script.rules), control_rules=len(b.script.rules),
                          approximate=a.allow_approximate, shares=a.shares_only))
    return dict(schema=SCHEMA, difficulty="standard", symbol="difficulty-easy", value=3,
                build=digest(asdict(converted.profile_pin(188329))), package=tree, seats=seats,
                experiment=digest(verified), control=digest(other), ticks=TICKS,
                training_eligible=False, calibrated=False)


def query(game, seat, expected):
    """Observe the operand of the real difficulty comparison on a throw-away copy."""
    original = game.s.controllers[seat]
    c, unobserved = deepcopy(original), deepcopy(original)
    actual = Counter()
    test = Frame.test

    def observed(f, value, *args):
        result = test(f, value, *args)
        if f.op == "difficulty":
            actual[value, bool(result)] += 1
        return result

    view = game.world.observe(seat)
    with patch.object(Frame, "test", observed):
        orders = c(view)
    require(orders == unobserved(view) and machine_digest(c) == machine_digest(unobserved),
            "instrumentation changed scan")
    require({n for n, _ in actual} == {expected} and c.xs_calls > 0, "difficulty or XS")
    return dict(value=expected, tests=sum(actual.values()), true=actual[expected, True], xs=c.xs_calls)


def _attempted_setup(policy, view, failure):
    """Replay a rejected scan on a disposable policy. Never commit these writes."""
    dispatch = Frame.dispatch
    result = {}
    held = machine_digest(policy)

    def observe(frame, row, fact):
        value = dispatch(frame, row, fact)
        if row[0] in ("set-difficulty-parameter", "up-set-defense-priority", "up-set-offense-priority"):
            memory = frame.state.memory
            result["difficulty"] = dict(memory.get("difficulty", {}))
            result["priority_sizes"] = [len(memory.get("priorities", {}).get(i, {})) for i in (0, 1)]
        elif row[0] == "up-assign-builders":
            quotas = frame.state.memory.get("builder_quota", {})
            result["builder_quotas"] = len(quotas)
            result["disabled_builder_quotas"] = sum(n == -1 for n in quotas.values())
        return value

    with patch.object(Frame, "dispatch", observe):
        try:
            policy(view)
        except ScriptError as exc:
            def key(e):
                return e.rule, e.operation, e.kind, e.reason
            require(key(exc) == key(failure) and held == machine_digest(policy)
                    and policy.last_view is None, "instrumented refusal changed")
        else:
            raise CheckFailed("unreproduced strict refusal")
    return result


def refusals(game):
    """Try both seats separately, leaving the original match at tick zero."""
    refused = []
    w = game.world
    before = w.checksum()
    for k in SEATS:
        c = deepcopy(game.s.controllers[k])
        held = machine_digest(c)
        try:
            c(w.observe(k))
        except ScriptError as exc:
            require(held == machine_digest(c) and w.checksum() == before and c.last_view is None,
                    "strict rollback")
            operation = exc.operation if exc.operation in (
                "set-difficulty-parameter", "up-set-defense-priority", "set-strategic-number",
                "up-assign-builders", "xs-script-call") else "other"
            row = dict(seat=k, tick=0, pc=exc.rule, operation=operation,
                       approximate=exc.kind == "approximate", rollback=True)
            if game.identity.get("reactions") or game.identity.get("script_priority_defaults"):
                row["before_rollback"] = _attempted_setup(deepcopy(game.s.controllers[k]), w.observe(k), exc)
                require(w.checksum() == before, "diagnostic mutated world")
                match = re.fullmatch(r"register:extended-strategic:([0-9]{3,5})", exc.reason)
                if match:
                    row["out_of_range_sn"] = int(match[1])
            refused.append(row)
    return refused

class Purchases:
    """Reconcile accepted orders, charges, completions, deliveries and refunds for this opening."""
    def __init__(self, world):
        self.cursor = len(world.events)
        self.queues = defaultdict(deque)
        self.sites = {}
        self.totals = {k: Counter() for k in SEATS}
        self.first = {k: {} for k in SEATS}

    def settle(self, w, before):
        events = w.events[self.cursor:]
        self.cursor = len(w.events)
        accepted = Counter((e["owner"], e["actor"], e["verb"], e["item"])
                           for e in events if e["event"] == "accepted")
        for k in SEATS:
            p = w.players[k]
            costs = [0] * 4
            refunds = [0] * 4
            for e in events:
                kind, uid = e["event"], e["actor"]
                if kind not in ("queued", "foundation", "build_cancelled", "trained", "constructed", "delivery"):
                    continue
                if (e.get("owner") or w.units[uid].owner) != k:
                    continue
                self.totals[k][kind] += 1
                if kind == "delivery":
                    continue
                if kind in ("queued", "foundation"):
                    queue = kind == "queued"
                    name = e["item"] if queue else w.units[uid].kind
                    actor = uid if queue else e["builder"]
                    verb = "train" if queue else "build"
                    charge = tuple(e["cost"])
                    require(accepted[k, actor, verb, name] == 1 and any(charge)
                            and p.types[name].cost == charge, "purchase without matching order or price")
                    costs = [a+b for a, b in zip(costs, charge)]
                    if queue:
                        self.queues[uid].append((name, e["tick"], charge))
                    else:
                        require(uid not in self.sites, "duplicate foundation")
                        self.sites[uid] = (name, e["tick"], charge)
                    continue
                name, paid, charge = (self.queues[uid].popleft() if kind == "trained"
                                      else self.sites.pop(uid))
                require(name == e["kind_name"] and paid < w.tick, "completion identity")
                if kind == "build_cancelled":
                    require(accepted[k, uid, "cancel_build", ""] == 1 and uid not in w.units
                            and all(0 <= r <= c for r, c in zip(e["refund"], charge)), "cancellation")
                    refunds = [a+b for a, b in zip(refunds, e["refund"])]
                else:
                    unit = w.units[e["target"] if kind == "trained" else uid]
                    require((unit.owner, unit.kind, unit.builders_needed) == (k, name, 0), "completion")
                    if name in ("villager", "house"):
                        self.first[k].setdefault(name, dict(paid=paid, price=charge, completed=w.tick))
            previous = before[k]
            for key, delta in (("spent", costs), ("refund", refunds)):
                require([a-b for a, b in zip(p.totals.get(key, (0,)*4), previous[key])] == delta,
                        f"ledger at tick {w.tick}")
        # Includes the conservation equation for all sources of stock.
        audit(w)

    def summary(self, game, k):
        p = game.world.players[k]
        require(set(self.first[k]) == {"villager", "house"} and self.totals[k]["delivery"]
                and sum(p.totals.get("delivered", ())) > 0 and game.orders[k]
                and game.decisions[k] == TICKS//2 and not game.failed[k], "incomplete economic evidence")
        return dict(first=self.first[k], counts=dict(self.totals[k]), spent=p.totals["spent"],
                    refunded=p.totals.get("refund", [0]*4), delivered=p.totals["delivered"],
                    decisions=game.decisions[k], orders=game.orders[k], rejected=game.failed[k],
                    approximate_calls=game.approximations[k])


def short_run(target, control, fresh):
    queries = [dict(seat=k, standard=query(target, k, 3), moderate=query(control, k, 2)) for k in SEATS]
    w = target.world
    purchases = Purchases(w)
    sequence, observations, commands, machines = sha256(), sha256(), sha256(), sha256()
    resumed = None
    reaction_orders, group_orders, uncertain = Counter(), Counter(), Counter()
    assisted = Counter()
    for tick in range(TICKS):
        if tick == 294:
            point = freeze_research(target)
            try:
                restore_research(point, control)
            except ValueError:
                require(control.world.tick == 0, "mutated control on failed restore")
            else:
                raise CheckFailed("cross-difficulty restore")
            resumed = restore_research(point, fresh())
        before = {k: {key: tuple(w.players[k].totals.get(key, (0,)*4))
                      for key in ("spent", "refund")} for k in SEATS}
        target.advance(1)
        require(not target.error and w.tick == tick+1, f"script or game stopped at tick {tick}")
        purchases.settle(w, before)
        sequence.update(w.checksum().encode())
        if tick % 2 == 0:
            for k, c in target.s.controllers.items():
                require(c.last_view.owner == k and c.last_view.tick == tick, "observation clock")
                observations.update(codec.digest(asdict(c.last_view)).encode())
                commands.update(codec.digest([asdict(o) for o in c.orders]).encode())
                machines.update(machine_digest(c).encode())
                reaction_orders[k] += len(c.reaction_orders)
                group_orders[k] += len(c.group_orders)
                uncertain[k] += c.approximation_counts.get("count:gaia-incomplete", 0)
                assisted[k] += len(c.assisted)
        if resumed is not None:
            resumed.advance(1)
            require(not resumed.error and w.checksum() == resumed.world.checksum(),
                    f"divergent world at tick {tick+1}")
            for k in SEATS:
                c, other = target.s.controllers[k], resumed.s.controllers[k]
                require((machine_digest(c), c.last_view, c.orders) ==
                        (machine_digest(other), other.last_view, other.orders),
                        f"divergent seat {k} at tick {tick+1}")
            if w.tick == 306:
                require(freeze_research(target) == freeze_research(resumed), "full state")
                resumed = None
    players = []
    for k in SEATS:
        c = target.s.controllers[k]
        settings = c.state.memory.get("difficulty")
        require(settings == ({0: 100, 1: 100} if target.identity.get("reactions") else None),
                "unexpected reaction parameters")
        if target.identity.get("script_priority_defaults"):
            banks = c.state.memory.get("priorities", {})
            sizes = [len(banks.get(i, {})) for i in (0, 1)]
            require(all(sizes) and all(code >= 0 for bank in banks.values() for code in bank),
                    "priority coverage")
        else:
            sizes = None
        gaia = dict(exact=c.state.counters["gaia/exact"], lower_bound=c.state.counters["gaia/lower-bound"],
                    upper_bound=c.state.counters["gaia/upper-bound"], unresolved=uncertain[k])
        if target.identity.get("script_gaia_counts"):
            require(gaia["lower_bound"] and gaia["unresolved"], "Gaia coverage")
        players.append(dict(seat=k, **purchases.summary(target, k), reaction_parameters=settings,
                            reaction_orders=reaction_orders[k], group_orders=group_orders[k],
                            priority_sizes=sizes, gaia=gaia, assisted=assisted[k]))
    return dict(queries=queries, players=players, world=w.checksum(), sequence=sequence.hexdigest(),
                observations=observations.hexdigest(), commands=commands.hexdigest(),
                machines=machines.hexdigest(), events=codec.digest(w.events),
                checkpoint=294, restored_ticks=12, moderate_restore_refused=True)


def _missing_site(controller, pc):
    """Classify a direct unresolved site without publishing identifiers or paths."""
    functions = controller.state.xs.library.functions
    sites = [(side, controller.script.resolve(row[1]).strip('"'))
             for number, side, row in controller.script.operations()
             if number == pc and row[0] == "xs-script-call" and len(row) == 2]
    missing = [(side, name) for side, name in sites if name not in functions]
    require(len(missing) == 1, "ambiguous unresolved site")
    side, name = missing[0]
    return dict(position=side, includes=len(controller.script.includes), functions=len(functions),
                case_variants=sum(key.casefold() == name.casefold() for key in functions))


def late_entry(game, fresh):
    """Compare an unused controller with a continuous one on the very same real seat view."""
    cold = deepcopy(dict(game.s.controllers))
    rows = []
    for tick in (10, 12):
        game.advance(tick-game.world.tick)
        require(not game.error and game.world.tick == tick, "continuous run failed")
        before = game.world.checksum()
        for seat in SEATS:
            view = game.world.observe(seat)
            require(view.age == 2, "Feudal start")
            deepcopy(game.s.controllers[seat])(view)
            row = dict(tick=tick, seat=seat, cold_refused=False)
            c = deepcopy(cold[seat])
            held = machine_digest(c)
            try:
                c(view)
            except ScriptError as exc:
                require(machine_digest(c) == held and c.last_view is None, "late scan rollback")
                row.update(cold_refused=True, pc=exc.rule, xs_calls=exc.xs_calls,
                           missing_xs=exc.kind == "missing-xs", rollback=True)
                if row["missing_xs"]:
                    row["site"] = _missing_site(c, exc.rule)
            require(before == game.world.checksum(), "probe altered world")
            rows.append(row)
    other = restore_research(freeze_research(game), fresh())
    for _ in range(6):
        game.advance(1)
        other.advance(1)
        require(not game.error and not other.error and game.world.checksum() == other.world.checksum(),
                "late continuation")
    require(game.world.tick == 18 and freeze_research(game) == freeze_research(other), "late full state")
    return dict(late_scans=rows, checkpoint=12, restored_ticks=6, complete_state_equal=True)


def run(args):
    pair, ai, tree = inputs()

    def fresh(control=False):
        return opening(pair, ai, diagnostic=args.diagnostic, reactions=args.reactions, control=control,
                       age=2 if args.late_entry else 1, priorities=args.priorities, gaia_counts=args.gaia_counts)

    target, control = fresh(), fresh(True)
    spec = identity(target, control, tree)
    if args.late_entry:
        spec.update(probe="late-entry", ticks=18)
    binding = digest(spec)
    report = dict(binding=binding, identity=spec, identified_only=args.identify,
                  training_eligible=False, calibrated=False)
    if args.identify:
        return report, 0
    pin(os.environ["EXPECTED_STANDARD_ID"], binding, "Standard identity")
    gaps = [public_gaps(inspect(target.s.controllers[k].script, service=Services)["gaps"]) for k in SEATS]
    report["gaps"] = gaps
    if not args.diagnostic:
        report["strict_refusals"] = refusals(target)
        if any(gaps) or report["strict_refusals"]:
            return report, 1
    else:
        # A diagnostic may measure a short window despite an unresolved site.
        # The interpreter still aborts the moment a missing function is invoked.
        require(all(not rows or (len(rows) == 1 and rows[0]["reason"] == "unresolved XS"
                                 and rows[0]["count"] == 1) for rows in gaps), "unexpected static gap")
    if args.late_entry:
        report.update(late_entry(target, fresh))
        return report, int(any(r["cold_refused"] for r in report["late_scans"]))
    report.update(short_run(target, control, fresh))
    return report, 0


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--strict", action="store_true", help="fail on any static or runtime gap")
    mode.add_argument("--diagnostic", action="store_true", help="explicit approximations and SHARES only")
    parser.add_argument("--identify", action="store_true", help="no scans, print the proposed input identity")
    parser.add_argument("--reactions", action="store_true", help="derive a separate posture + reaction experiment")
    parser.add_argument("--priorities", action="store_true", help="enable script groups and default priorities")
    parser.add_argument("--gaia-counts", action="store_true", help="prove Gaia predicates from the seat view")
    parser.add_argument("--late-entry", action="store_true", help="test a new controller during a Feudal start")
    args = parser.parse_args(argv)
    if args.late_entry and not args.diagnostic:
        parser.error("the independent late-entry test requires --diagnostic")
    try:
        report, status = run(args)
    except Exception as exc:
        # Private packages may include paths, text and literals in exceptions.
        report = dict(training_eligible=False, error=str(exc) if isinstance(exc, CheckFailed) else "input or execution")
        status = 2
    print(json.dumps(report, sort_keys=True, ensure_ascii=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
