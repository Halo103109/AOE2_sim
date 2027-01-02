"""Public archer microcases for comparing target acquisition to arrival.

The default fixture needs no external inputs. A verified local conversion
can be selected explicitly to repeat the same controls with registered rules.
"""
from argparse import ArgumentParser
import json

from sim import Grid, Order, Slot, World, converted
from sim.economy import audit
from sim.posture import PASSIVE, STAND


def run(task, *, reverse, opponent_fires, return_fire=False, pair=None):
    if task not in ("idle", "move", "patrol", "rally"):
        raise ValueError(task)
    face = -1 if reverse else 1
    systems = dict(pair.options["systems"]) if pair else {"construction": {}}
    systems["posture"] = {"return_fire": True} if return_fire else {}
    civ = "britons" if pair else ""
    slots = [Slot(1, age=2, facing=face, stock=(0, 25, 45, 0), civ=civ),
             Slot(2, age=2 if pair else 1, facing=-face, civ=civ)]
    w = World(Grid.plain(48, 32), slots, hz=2, rules=pair.rules if pair else None, systems=systems)

    def pos(x, y=16.5):
        return (48 - x if reverse else x, y)

    def issue(seat, order):
        receipt, = w.issue({seat: [order]})
        if tuple(receipt) != (seat, order.actor, ""):
            raise RuntimeError(receipt)

    base = pair.options["base"] if pair else "town_center"
    w.spawn(1, base, pos(5, 6))
    w.spawn(2, base, pos(43, 24))
    target = w.spawn(2, "archer", pos(23.5))
    issue(2, Order(target, "stance", STAND if opponent_fires else PASSIVE))
    goal = pos(29.5)
    if task == "rally":
        if pair:
            w.spawn(1, "barracks", pos(12.5, 6.5))
        site = w.spawn(1, "range", pos(10.5))
        issue(1, Order(site, "rally", point=goal))
        issue(1, Order(site, "train", item="archer"))
        if w.observe(1).stock != (0, 0, 0, 0) or tuple(w.players[1].totals["spent"]) != (0, 25, 45, 0):
            raise RuntimeError("unexpected archer payment")
        for _ in range(100):
            w.step()
            if not w.units[site].queue:
                break
        else:
            raise RuntimeError("archer did not finish training")
        unit, = [e["target"] for e in w.events if e["event"] == "trained" and e["actor"] == site]
        if w.units[unit].kind != "archer" or w.units[unit].order != Order(unit, "move", point=goal):
            raise RuntimeError("missing rally")
    else:
        unit = w.spawn(1, "archer", pos(20.5 if task == "idle" else 11.5))
        if task != "idle":
            issue(1, Order(unit, task, point=goal))
    start = w.tick
    lock = None

    # The only opposing archer is our test target. Consult current sight only.
    def in_sight():
        return any(u.kind == "archer" and u.owner == 2 for u in w.observe(1).visible)

    first_sight = start if in_sight() else None
    for _ in range(90):
        w.step()
        if unit not in w.units or target not in w.units:
            break
        if first_sight is None and in_sight():
            first_sight = w.tick
        if w.units[unit].focus == target and lock is None:
            lock = w.tick
    audit(w)

    def first(event, actor, other=None):
        return next((e["tick"] for e in w.events if e["event"] == event and e["actor"] == actor
                     and (other is None or other == e.get("target")) and e.get("damage", 1) > 0), None)

    return dict(task=task, reverse=reverse, opponent_fires=opponent_fires, start=start, lock=lock, sight=first_sight,
                response=first("move_return_fire", unit, target), fire=first("fire", unit, target),
                arrive=first("arrive", unit), incoming=first("damage", target, unit),
                enemy_fired=first("fire", target, unit), outgoing=first("damage", unit, target), end=w.tick)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--return-fire", action="store_true")
    parser.add_argument("--profiles", help="verified profiles directory with live-v1")
    args = parser.parse_args()
    pair = converted.load("match", args.profiles) if args.profiles else None
    for task in ("idle", "move", "patrol", "rally"):
        for opponent_fires in (False, True):
            for reverse in (False, True):
                row = run(task, reverse=reverse, opponent_fires=opponent_fires,
                          return_fire=args.return_fire, pair=pair)
                print(json.dumps(row, sort_keys=True))
