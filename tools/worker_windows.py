"""Offline referee diagnostics for economic stalls in real, registered PER matches.

Keep player intent (last scan), order receipts, and physical resource accounting
separate. Never feed this report or referee-only map data back into a controller.
"""
from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

from sim import converted
from sim.accounting import summarize
from sim.economy import audit
from sim.map import SYMBOL
from sim.output import base_directory, setting
from sim.per.host_catalog import LABOR
from sim.per.host_restart import machine_digest
from sim.rules import RESOURCES, digest
from sim.studio.imports import Library
from sim.studio.packages import registry
from tools.behavior_profile import VARIANTS, build_research, validate_research
from tools.rl_training_eligibility import CLOCK_REASONS, SETTLED_REASONS

SCHEMA = "sim.research.worker_windows.v1"
FLOWS = ("collected", "delivered", "spent", "refund", "lost", "trade_in", "trade_out")
SHARES = {code: name[3:-len("-gatherer-percentage")] for code, name in LABOR.items()
          if name.endswith("-gatherer-percentage")}


def _accounts(player):
    return {key: tuple(player.totals.get(key, (0,) * len(RESOURCES))) for key in FLOWS}


def _water(grid, point):
    # Terrain only. A shared crossing or an obstacle on land is not open water.
    return grid.contains(point) and grid.rows[int(point[1])][int(point[0])] == SYMBOL["water"]


def _workforce(world, seat):
    """Classify current workers once. A boarded worker often has an idle order."""
    player = world.players[seat]
    groups, cargo, assignments = Counter(), Counter(), Counter()
    empty_fields = active_fields = spent_targets = blocked_water = 0
    for u in world.units.values():
        if u.owner != seat:
            continue
        if u.kind == "farm" and not u.builders_needed:
            node = world.nodes.get(u.resource_id)
            if node:
                active_fields += int(node.amount > 0)
                empty_fields += int(node.amount == 0)
        spec = player.types[u.kind]
        if not spec.gathers or u.builders_needed:
            continue
        if u.cargo:
            cargo[u.cargo_kind] += u.cargo
        if u.inside:
            groups["inside"] += 1
            continue
        groups[u.order.verb] += 1
        if (u.order.verb == "move" and u.blocked and spec.medium == "land"
                and _water(world.grid, u.order.point)):
            blocked_water += 1
        if u.order.verb == "gather":
            node = world.nodes.get(u.order.target)
            if node:
                assignments[node.kind] += 1
                spent_targets += int(not node.amount and not u.returning and not u.cargo)
    return dict(workers=sum(groups.values()), inside=groups.pop("inside", 0),
                idle_outside=groups.pop("idle", 0), other_orders=dict(groups),
                carrying=dict(cargo), gather_orders=dict(assignments),
                empty_target_without_load=spent_targets, blocked_water_moves=blocked_water,
                nonempty_farms=active_fields, depleted_farms=empty_fields)


def _script_view(ai):
    """Last actual scan only. Resource identifiers are scoped to this seat."""
    v = ai.last_view
    weights = {name: ai.strategic[i] for i, name in SHARES.items() if i in ai.strategic}
    if v is None:
        return dict(tick=None, shares=weights)
    current, remembered = Counter(), Counter()
    for _, kind, _, amount, _, seen_at in v.resources:
        if amount:
            (current if seen_at == v.tick else remembered)[kind] += 1
    return dict(tick=v.tick, shares=weights, visible_nonempty=dict(current),
                remembered_nonempty=dict(remembered))


class _Window:
    def __init__(self, battle, seat):
        self.seat = seat
        self.start = _accounts(battle.world.players[seat])
        self.scans = battle.decisions[seat]
        self.accepted, self.rejected = Counter(), Counter()
        self.carrier_conflicts = self.rally_conflict_scans = 0
        self.attempts = self.approximations = 0
        self.approach_interruptions = self.farm_interruptions = 0
        self.water_moves = 0
        self.delivered = self.start["delivered"]
        self.last_delivery = {}

    def scan(self, battle, tick):
        ai = battle.s.controllers[self.seat]
        if ai.last_view is None or ai.last_view.tick != tick:
            return
        self.approximations += sum(ai.approximation_counts.values())
        blocked = sum(reason == "carrier_already_reserved" for _, _, reason in ai.blocked)
        for verb, target, reason in ai.blocked:
            if verb == "build" and reason == "approach_interrupted":
                self.approach_interruptions += 1
                self.farm_interruptions += int(target == "farm")
        self.carrier_conflicts += blocked
        self.rally_conflict_scans += int(blocked > 0 and any(o.verb == "rally" for o in ai.orders))
        # Count proposals separately from physical receipts. A single actor can
        # receive both an independent rally and an ordinary production order.
        self.attempts += sum(o.verb == "gather" and o.actor in ai.assisted for o in ai.orders)

    def after_step(self, world):
        # Cargo and bank stock can change without any delivery. Use the actual
        # cumulative delivery account, including trades and payouts only when the
        # engine itself records them there. Tick denotes the *end* of the step.
        live = tuple(world.players[self.seat].totals.get("delivered", self.delivered))
        if live != self.delivered:
            for r, x, y in zip(RESOURCES, self.delivered, live):
                if y > x:
                    self.last_delivery[r] = world.tick
            self.delivered = live

    def receipt(self, battle, event):
        verb = event["verb"]
        if event["event"] != "accepted":
            self.rejected[verb] += 1
            return
        self.accepted[verb] += 1
        if verb != "move" or not _water(battle.world.grid, event["point"]):
            return
        # The worker may have died during this step. Only look up its identity
        # in the issuing seat's pre-step scan, never a stale or foreign view.
        view = battle.s.controllers[self.seat].last_view
        if view is not None and view.tick == event["tick"]:
            actor = next((u for u in view.own if u.id == event["actor"]), None)
            if actor is not None:
                spec = battle.world.players[self.seat].types[actor.kind]
                self.water_moves += int(spec.medium == "land" and bool(spec.gathers))

    def close(self, battle):
        w = battle.world
        p = w.players[self.seat]
        diff = {k: dict(zip(RESOURCES, (v - prev for v, prev in zip(values, self.start[k]))))
                for k, values in _accounts(p).items()}
        observation = _script_view(battle.s.controllers[self.seat])
        return dict(age=p.age, stock=dict(zip(RESOURCES, p.stock)), flows=diff,
                    workforce=_workforce(w, self.seat), last_scan=observation,
                    last_delivery_tick=self.last_delivery,
                    scans=battle.decisions[self.seat] - self.scans, approximation_calls=self.approximations,
                    build_approach_interruptions=self.approach_interruptions,
                    farm_approach_interruptions=self.farm_interruptions,
                    accepted_worker_water_moves=self.water_moves,
                    helper_gather_proposals=self.attempts, accepted=dict(self.accepted),
                    rejected=dict(self.rejected), carrier_reservation_failures=self.carrier_conflicts,
                    scans_with_rally_and_carrier_failure=self.rally_conflict_scans)


def _check_trace(world, *, verify_counts=False):
    if not world.trace or len(world.events) != sum(world.counts.values()):
        raise ValueError("full event recording must start at match setup")
    if verify_counts and Counter(e["event"] for e in world.events) != Counter(world.counts):
        raise ValueError("event kinds differ from the recorded counts")


def _status(battle):
    if battle.error:
        return "execution_error"
    outcome = battle.world.outcome
    return outcome["status"] if outcome else "observation_limit"


def _ending(world, status):
    """A displayed win or draw may have been decided by the clock."""
    if status in ("execution_error", "observation_limit"):
        return status, None
    settlement = world.systems.endgame if world.systems else None
    if settlement is not None:
        reason = settlement.reason  # public outcome.detail can be off
    else:
        reason = "timeout" if status == "timeout" else world.victory
    if status == "timeout" or reason in CLOCK_REASONS:
        return "clock_expired", reason
    if status in ("win", "draw") and reason in SETTLED_REASONS:
        return "natural", reason
    return "unverified", reason


def _hash_events(events):
    h = sha256()
    for event in events:
        h.update(bytes.fromhex(digest(event)))
    return h.hexdigest()


def observe(battle, *, seconds, window_s=30, on_window=None):
    """Advance through Battle with no substitutions, no world edits and no extra decisions."""
    if any(type(n) is not int or n < 1 for n in (seconds, window_s)):
        raise ValueError("positive whole seconds required")
    w = battle.world
    if (battle.s.mode != "match" or not w.players or set(w.players) != set(battle.s.scripts)
            or battle.closed):
        raise ValueError("use a live match with a script in every seat")
    _check_trace(w, verify_counts=True)
    case = validate_research(battle)
    start, stop = w.tick, min(w.tick + w.hz * seconds, w.limit)
    if stop <= start:
        raise ValueError("no simulation time left")
    rows = []
    battle.start()
    while w.tick < stop and not battle.closed:
        since = w.tick
        seats = {k: _Window(battle, k) for k in w.players}
        edge = min(stop, since + w.hz * window_s)
        while w.tick < edge and not battle.closed:
            tick, offset = w.tick, len(w.events)
            battle.advance(1)
            if w.tick == tick and not battle.closed:
                raise RuntimeError("driver did not advance")
            if not battle.error:
                for seat in seats.values():
                    seat.scan(battle, tick)
                    seat.after_step(w)
            for event in w.events[offset:]:
                if event["event"] in ("accepted", "rejected"):
                    seats[event["owner"]].receipt(battle, event)
        _check_trace(w)
        if not battle.error:
            audit(w)
        row = dict(from_tick=since, to_tick=w.tick, world=w.checksum(),
                   seats={str(k): seat.close(battle) for k, seat in seats.items()})
        rows.append(row)
        if on_window is not None:
            on_window(row)
    _check_trace(w, verify_counts=True)
    if not battle.error and validate_research(battle) != case:
        raise ValueError("research inputs changed during observation")
    # Never turn a truncated or failed run into a clean ledger.
    ledger = None if battle.error else summarize(w)["reconciliation"]
    status = _status(battle)
    termination, reason = _ending(w, status)
    scripts = {str(k): {name: package[name] for name in ("digest", "civ", "approximate", "labor")}
               for k, package in battle.s.scripts.items()}
    return dict(schema=SCHEMA, training_eligible=False, role="referee", hz=w.hz,
                seed=battle.s.seed, from_tick=start, requested_seconds=seconds, limit_tick=w.limit, tick=w.tick,
                status=status, termination=termination, reason=reason, identity=case, scripts=scripts,
                age_ticks={str(k): {str(n): t for n, t in ages.items()} for k, ages in w.ages.items()},
                winners=list(w.outcome["winners"]) if w.outcome else [],
                controllers={str(k): machine_digest(ai) for k, ai in battle.s.controllers.items()},
                world=w.checksum(), event_count=len(w.events), event_types=dict(w.counts),
                events=_hash_events(w.events),
                accounts=digest({str(k): p.totals for k, p in w.players.items()}),
                reconciliation=ledger, windows=rows)


def main(argv=None):
    p = ArgumentParser(description=__doc__)
    p.add_argument("--ai", required=True, help="key of a locally registered script, used on both seats")
    p.add_argument("--civ", default="")
    p.add_argument("--seed", type=int, default=771)
    p.add_argument("--difficulty", default="extreme")
    p.add_argument("--variant", choices=VARIANTS, default="baseline")
    p.add_argument("--independent-rally", action="store_true")
    p.add_argument("--passenger-exits", action="store_true",
                   help="allow distinct named occupants of one building to exit in the same scan")
    p.add_argument("--script-water-move", action="store_true",
                   help="test shore targeting for explicit land worker moves to water")
    p.add_argument("--script-farm-counts", action="store_true",
                   help="test direct farm counts excluding visibly spent fields")
    p.add_argument("--seconds", type=int, default=180)
    p.add_argument("--limit", type=int, default=5400, help="world time limit, independent of observation")
    p.add_argument("--window", type=int, default=30)
    p.add_argument("--profiles", type=Path)
    p.add_argument("--ai-config", type=Path)
    p.add_argument("--data-dir", type=Path)
    p.add_argument("--output", type=Path, help="new JSON output, defaults to stdout")
    options = p.parse_args(argv)
    if options.output and options.output.exists():
        p.error("output already exists")
    try:
        pair = converted.load("match", options.profiles)
        path = options.ai_config or setting(Path.cwd(), "AOE2_STUDIO_AI")
        manual = registry(Path(path), *converted.script_catalog(pair)) if path else {}
        library = Library(base_directory(options.data_dir), pair, manual)
        if library.error:
            raise ValueError(library.error)
        seat = dict(ai=options.ai, civ=options.civ, difficulty=options.difficulty)
        config = dict(mode="match", seed=options.seed, limit_s=options.limit,
                      seats=[dict(seat), dict(seat)])
        b = build_research(config, pair, scripts=library.scripts(), variant=options.variant,
                           independent_rally=options.independent_rally, trace=True,
                           script_water_move=options.script_water_move,
                           script_farm_counts=options.script_farm_counts,
                           script_release_intent=options.passenger_exits)
        result = observe(b, seconds=options.seconds, window_s=options.window)
        raw = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=1)
        if options.output:
            with options.output.open("x", encoding="utf8") as target:
                print(raw, file=target)
        else:
            print(raw)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"worker diagnostics failed: {exc}", file=sys.stderr)
        return 2
    if result["status"] == "execution_error":
        print(b.error, file=sys.stderr)
        return 3
    return 0 if result["reconciliation"]["ok"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
