"""Close contact with an unmodified Standard opponent in seat two.

Seat one receives only the scenario orders. These are mechanics checks,
not evidence that the official policy would initiate a march or designate
an enemy unit in a full game. Use separate checkouts for before and combat.
"""
from argparse import ArgumentParser
from copy import deepcopy
import os

from sim import Grid, Order, Slot, World, accounting
from sim.combat import separation
from sim.economy import audit
from sim.posture import PASSIVE
from sim.rules import digest
from sim.startup import ENGINE
from tools import standard_pressure as pressure
from tools import standard_probe as sp
from tools.standard_combat import emit


def issue(w, order):
    row, = w.issue({1: [order]})
    sp.require(not row[2], "scenario order rejected")


def arrange(rules, book, reverse, case):
    def pos(x, y):
        return (80 - x if reverse else x, y)

    if case != "castle":
        w, _, _ = pressure.field(rules, book, 0, 7, reverse)
        mover = w.spawn(1, "archer", pos(24.5, 40.5))
        foe = w.spawn(2, "archer", pos(36.5, 40.5))
        if case == "passive":
            issue(w, Order(mover, "stance", PASSIVE))
        issue(w, Order(mover, "move", point=pos(42.5, 40.5)))
        return w, mover, foe, None

    face = -1 if reverse else 1
    slots = [Slot(i, age=3, civ="britons", cap=100, facing=face if i == 1 else -face, stock=pressure.STOCK)
             for i in (1, 2)]
    w = World(Grid.plain(80, 80), slots, hz=2, seed=771, limit_s=5400,
              rules=rules, systems=book["systems"], victory="conquest")
    w.spawn(1, "town_center", pos(16, 40))
    w.spawn(2, "town_center", pos(64, 40))
    castle = w.spawn(1, "castle", pos(28, 40))
    w.spawn(1, "villager", pos(42.5, 36.5))
    ram = w.spawn(2, "ram", pos(34.5, 42.5))
    worker = w.spawn(2, "villager", pos(37.5, 39.5))
    w.spawn(2, "outpost", pos(48.5, 40.5))
    w.spawn(2, "barracks", pos(55.5, 40.5))
    for y in (33, 47):
        for x in (68, 71, 74):
            w.spawn(2, "house", pos(x, y))
    for y in (36.5, 43.5):
        for i in range(8):
            w.spawn(2, "villager", pos(60.5 + i, y))
    w.resource("wood", pos(43.5, 39.5), 100)
    return w, castle, worker, ram


def measure(setup, template, case, reverse, arm):
    w, actor, foe, ram = setup
    ai = deepcopy(template)
    home, = [u.pos for u in w.observe(2).own if u.kind == "town_center"]
    sp.require(ai.seat.home == home and ai.seat.grid.rows == w.grid.rows, "map mismatch")
    exit_tick = lock = None
    moved = False
    for tick in range(24 if ram else 60):
        sp.require(w.tick == tick and not w.outcome, "short window")
        if tick % 2 == 0:
            orders = tuple(ai(w.observe(2)))
            rows = w.issue({2: orders})
            ai.acknowledge(tick, rows)
            moved |= any(o.actor == foe and o.verb == "move" and not row[2] for o, row in zip(orders, rows))
        if ram and tick == 1:
            sp.require(w.units[actor].focus == ram, "missing first lock")
            issue(w, Order(actor, "attack", w.contact_id(1, foe)))
        w.step()
        audit(w)
        if ram:
            w.observe(1)
            u = w.units[actor]
            if exit_tick is None and foe in w.units:
                v = w.units[foe]
                if separation(u, v, w.spec(u), w.spec(v)) > w.spec(u).reach + 1e-8:
                    sp.require(moved and u.aiming == foe and foe in w.players[1].visible, "unobserved exit")
                    exit_tick = w.tick
            if w.tick > 1 and lock is None and u.focus == ram:
                lock = w.tick

    def first(tag, unit, target=None, after=0):
        return next((e["tick"] for e in w.events if e["event"] == tag and e["actor"] == unit
                     and (target is None or e.get("target") == target)
                     and e["tick"] > after and e.get("damage", 1) > 0), None)

    sp.require(accounting.summarize(w)["reconciliation"]["ok"], "accounting")
    row = dict(case=case, reverse=reverse, trace=digest(w.events))
    if ram:
        fire = first("fire", actor, ram, 1)
        # Exclude the volley released before the scenario's manual designation.
        launch, = [e for e in w.events if e["event"] == "fire" and e["actor"] == actor
                   and e["target"] == ram and e["tick"] == 1]
        sp.require(exit_tick and lock and fire and exit_tick < lock <= fire
                   and launch["impact"] < fire, "not a distinct second volley")
        hit = first("damage", actor, ram, fire)
        sp.require(hit and w.counts["guard_resumed"] == 1, "missing impact or return to guard")
        change, = [e for e in w.events if e["event"] == "guard_resumed" and e["actor"] == actor]
        by_range = change.get("reason") == "castle_range_exit"
        sp.require(by_range == (arm == "combat") and change["tick"] + 1 == lock, "wrong guard transition")
        row.update(exit=exit_tick, guard=change["tick"], lock=lock, fire=fire, damage=hit)
    else:
        row.update(incoming=first("fire", foe, actor), incoming_damage=first("damage", foe, actor),
                   fire=first("fire", actor, foe), damage=first("damage", actor, foe),
                   reply=first("move_return_fire", actor, foe), arrive=first("arrive", actor))
        sp.require(row["incoming"] and row["arrive"], "missing contact or arrival")
        if case == "passive":
            sp.require(not (row["reply"] or row["fire"] or row["damage"]), "passive attacked")
        elif arm == "combat":
            sp.require(row["fire"] and row["reply"] == row["fire"] and row["damage"]
                       and row["incoming"] < row["fire"] < row["damage"] < row["arrive"], "no moving response")
        else:
            sp.require(not row["reply"] and row["fire"] and row["arrive"] < row["fire"], "wrong control")
    return row


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--arm", required=True, choices=("before", "combat"))
    parser.add_argument("--identify", action="store_true")
    args = parser.parse_args(argv)
    tag = dict(arm=args.arm, seed=771, difficulty="standard", approximate=True,
               training_eligible=False, calibrated=False)
    try:
        pair, package, tree = sp.inputs()
        cases, bindings = [], []
        for reverse in (False, True):
            for castle in (False, True):
                book, policy = pressure.setup(pair, package, args.arm, reverse, castle=castle)
                for case in (("castle",) if castle else ("move", "passive")):
                    setup = arrange(pair.rules, book, reverse, case)
                    cases.append((setup, policy, case, reverse))
                    bindings.append([case, reverse, policy.script.digest, policy.catalog.digest, book,
                                     setup[0].checksum()])
        identity = digest(["standard-contacts-v1", tag, ENGINE, pair.rules.fingerprint, tree, bindings])
        if args.identify:
            emit(**tag, identity=identity)
            return 0
        sp.pin(os.environ.get("EXPECTED_STANDARD_CONTACTS_ID"), identity, "unapproved setup")
        rows = [measure(*args_for_case, args.arm) for args_for_case in cases]
        emit(**tag, identity=identity, rows=rows)
        return 0
    except Exception as exc:
        emit(**tag, error=str(exc) if isinstance(exc, sp.CheckFailed) else "input or execution")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
