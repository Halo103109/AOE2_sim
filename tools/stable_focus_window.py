"""Offline counterfactuals on disposable copies of an untouched two-script game.

No external points, changes to the scripts, policy input, saved experiments or
winning criteria. Only the uninterrupted control advances to the next window.
"""
from argparse import ArgumentParser
from hashlib import sha256
import json
import sys
from unittest.mock import patch

from sim import combat
from sim.per.host_facts import Facts
from sim.posture import BuildingGuard
from tools import stable_probe as probe
from tools.stable_combat import evidence


def _frame(battle):
    w = battle.world
    probe.check(not battle.closed, f"game ended before the window finished at {w.tick}")
    return probe.advance(battle, w.tick, len(w.events))


def _summary(battle, initial):
    probe.verify_world(battle.world)
    rows = []
    for before, after in zip(initial, evidence(battle)["seats"], strict=True):
        orders = {verb: count - before["army_orders"][verb] for verb, count in after["army_orders"].items()
                  if count != before["army_orders"][verb]}
        rows.append(dict(seat=after["seat"], orders=orders, fire=after["army_fire"] - before["army_fire"],
                         hits=after["damage_by_source"]["army"] - before["damage_by_source"]["army"]))
    return rows


def _compare(fresh, point, control, initial, rule):
    """Use the real optional fact implementation only while evaluating the requested guard."""
    trial = probe.branch.restore(point, fresh)
    probe.check(probe.branch.freeze(trial).state == point.state, "restored window state")
    original = Facts.execute
    uses = [0, 0]
    first_change = world_change = None

    def observe(service, frame, op, args):
        if op != "player-valid" or (rule is not None and frame.pc != rule):
            return original(service, frame, op, args)
        probe.check(not service.focus_zero_valid, "expected an unmodified focus policy")
        tag = "player:focus-zero-valid"
        count = frame.approximation_counts[tag]
        service.focus_zero_valid = True
        try:
            result = original(service, frame, op, args)
        finally:
            service.focus_zero_valid = False
        uses[service.view.owner - 1] += frame.approximation_counts[tag] - count
        return result

    with patch.object(Facts, "execute", observe):
        for expected in control:
            actual = _frame(trial)
            if first_change is None and actual != expected:
                first_change = actual["tick"]
            if world_change is None and actual["world"] != expected["world"]:
                world_change = actual["tick"]
    return dict(uses=uses, first_frame_change=first_change, first_world_change=world_change,
                seats=_summary(trial, initial))


def _defense(battle, actor, control, *, recover):
    """Test one loss in a disposable fork. No new order, sight, target or cooldown."""
    world = battle.world
    probe.check(actor in world.units and "building_guard" not in world.systems.modules, "guard control")
    unit = world.units[actor]
    probe.check(BuildingGuard.resumes(unit, world.spec(unit)), "expected a fixed defense with an attack order")
    start = world.tick
    plan = combat.plan
    row = dict(first_world_change=None, eligible_frames=0, first_fire=None, volleys=0, hits=0,
               damage=0, guard_resumed=0, first_retask=None)

    def inspect(w, u, moves, committed):
        if recover and w is world and u.id == actor and w.tick == start + 1:
            # The same optional module used by full runs, visible only for this
            # planning call. Neither the controller nor the frame encoder sees it.
            with patch.dict(w.systems.modules, building_guard=BuildingGuard({})):
                return plan(w, u, moves, committed)
        return plan(w, u, moves, committed)

    with patch.object(combat, "plan", inspect):
        for index, expected in enumerate(control):
            if index and actor in world.units and unit.ready <= world.tick + 1:
                targets = (world.units[k] for k in world.players[unit.owner].visible if k in world.units)
                row["eligible_frames"] += any(
                    not v.inside and not world.allied(unit.owner, v.owner)
                    and combat.can_fire(unit, v, world.spec(unit), world.spec(v)) for v in targets)
            offset = len(world.events)
            frame = _frame(battle)
            if not recover:
                probe.compare(expected, frame)
            if row["first_world_change"] is None and frame["world"] != expected["world"]:
                row["first_world_change"] = world.tick
            if not index:
                row["after_loss"] = unit.order.verb
            for e in world.events[offset:]:
                if e["actor"] != actor:
                    continue
                tag = e["event"]
                if tag == "guard_resumed":
                    row["guard_resumed"] += 1
                elif tag == "accepted" and e["verb"] in ("attack", "guard", "idle"):
                    if row["first_retask"] is None:
                        row["first_retask"] = e["tick"]
                elif tag == "fire":
                    row["volleys"] += 1
                    if row["first_fire"] is None:
                        row["first_fire"] = e["tick"]
                elif (tag == "damage" and e["damage"] > 0 and type(e["target"]) is int
                      and e["target"] >> 32 == 3 - unit.owner):
                    row["hits"] += 1
                    row["damage"] += e["damage"]
    probe.verify_world(world)
    return row


def windows(args, pair, scripts):
    def fresh():
        return probe.opening(args, pair, scripts)

    live = fresh()
    chain = sha256(bytes.fromhex(probe.codec.digest(probe.state(live, 0))))
    results = []
    guard = getattr(args, "guard", None)
    times = sorted([*args.at, guard[0]]) if guard else args.at
    for tick in times:
        defense = bool(guard and tick == guard[0])
        while live.world.tick < tick:
            chain.update(bytes.fromhex(probe.codec.digest(_frame(live))))
        point = probe.branch.freeze(live)
        initial = None if defense else evidence(live)["seats"]
        control = [_frame(live) for _ in range(args.ticks + int(defense))]
        for expected in control:
            chain.update(bytes.fromhex(probe.codec.digest(expected)))
        if defense:
            actor = guard[1] << 32 | guard[2]
            original = _defense(probe.branch.restore(point, fresh()), actor, control, recover=False)
            recovery = _defense(probe.branch.restore(point, fresh()), actor, control, recover=True)
            results.append(dict(start=tick, stop=live.world.tick, verified_frames=len(control),
                                frames_sha256=chain.hexdigest(), defense=guard[1:],
                                control=original, recovery=recovery))
            continue
        baseline = _summary(live, initial)
        # A restore alone must reproduce every field of every control frame.
        replay = probe.branch.restore(point, fresh())
        for expected in control:
            probe.compare(expected, _frame(replay))
        probe.check(_summary(replay, initial) == baseline, "restored control attribution")
        del replay
        results.append(dict(start=tick, stop=live.world.tick, verified_frames=len(control),
                            control=baseline, frames_sha256=chain.hexdigest(),
                            selected=_compare(fresh(), point, control, initial, args.rule),
                            all_focus=_compare(fresh(), point, control, initial, None)))
    return results


def main(argv):
    parser = ArgumentParser(description=__doc__)
    parser.set_defaults(fixture=False)
    parser.add_argument("--seed", type=int, choices=(771, 772), default=771)
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--at", type=int, nargs="+", required=True, help="non-overlapping start ticks")
    parser.add_argument("--guard", type=int, nargs=3, metavar=("TICK", "SEAT", "OBJECT"),
                        help="also test a designated defense's next order loss, then observe --ticks frames")
    parser.add_argument("--ticks", type=int, default=60)
    parser.add_argument("--rule", type=int, required=True, help="zero-based index in the pinned expansion")
    args = parser.parse_args(argv)
    if (not 0 <= args.rule < 9736 or args.ticks < 1 or args.at[0] < 0 or args.at[-1] + args.ticks > 10800
            or any(a + args.ticks > b for a, b in zip(args.at, args.at[1:]))):
        parser.error("invalid rule or window for the registered 5400-second game")
    if args.guard:
        t, seat, local = args.guard
        if (seat not in (1, 2) or not 0 < local < 2**32 or t < 0 or t + 1 + args.ticks > 10800
                or any(at <= t + args.ticks and at + args.ticks > t for at in args.at)):
            parser.error("invalid or overlapping defense window")
    try:
        with probe.inputs(args) as (pair, scripts):
            rows = windows(args, pair, scripts)
    except Exception as error:
        why = str(error) if isinstance(error, probe.CheckFailed) else type(error).__name__
        print(json.dumps(dict(failed_check=why)), file=sys.stderr)
        return 2
    missing = []
    for row in rows:
        if "defense" in row:
            changed = row["recovery"]
            if (row["control"]["after_loss"] != "idle" or changed["after_loss"] != "guard"
                    or changed["guard_resumed"] != 1 or changed["first_world_change"] != row["start"] + 1):
                missing.append(row["start"])
        elif not sum(row["selected"]["uses"]):
            missing.append(row["start"])
    print(json.dumps(dict(schema="sim.stable.focus-window.v1", referee_only=True, calibrated=False,
                          training_eligible=False, counterfactual=True, engine=probe.branch.version(),
                          seed=args.seed, reverse=args.reverse, rule=args.rule, windows=rows,
                          unexercised_windows=missing), sort_keys=True))
    return int(bool(missing))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
