"""One controlled opponent, three reactions by an unmodified Standard controller.

These are hand-authored player-one orders for a single pinned synthetic map.
Never submit an invented player-two order or add units/stock to the world.
"""
from collections import Counter
from copy import deepcopy

from sim import Order
from sim.economy import audit
from sim.per.host_restart import machine_digest
from sim.rules import digest
from tools.behavior_profile import freeze_research
from tools.standard_probe import require

START = 2520
SPLIT = 2926
END = 3358


def actor(seat, number):
    return (seat << 32) | number


def opponent(tick, extra):
    """The only difference after SPLIT is one or two more paid scout orders."""
    def one(n, *args, **kwargs):
        return Order(actor(1, n), *args, **kwargs)

    if tick == 2520:
        return (one(23, "sell", item="stone"), one(7, "gather", -4), one(11, "gather", -19))
    if tick in (2522, 2526):
        return (one(23, "buy", item="wood"),)
    if tick == 2524:
        return (one(23, "sell", item="food"),)
    if tick == 2528:
        return (one(3, "build", item="barracks", point=(19.5, 34.5)),)
    if tick == 2530:
        return (one(12, "finish", actor(1, 26)), one(7, "finish", actor(1, 26)))
    if tick == 2804:
        return (one(12, "build", item="stable", point=(22.5, 33.5)),)
    if tick == 2806:
        return (one(8, "finish", actor(1, 27)), one(7, "finish", actor(1, 27)))
    if tick == 2866 or (tick == SPLIT and extra >= 1) or (tick == 3068 and extra == 2):
        return (one(27, "train", item="scout"),)
    return ()


def payment(world, order, stock, events, receipts):
    producer = world.units[order.actor]
    p = world.players[2]
    require((producer.owner, producer.kind, producer.builders_needed) == (2, "barracks", 0)
            and order.item == "spearman" and producer.id == actor(2, 26), "production site")
    require(any(a == 2 and b == order.actor and not reason for a, b, reason in receipts), "receipt")
    require(len(producer.queue) == 1 and producer.queue[0].item == order.item, "queue")
    cost = tuple(a-b for a, b in zip(stock, p.stock))
    require(cost == p.types[order.item].cost == (35, 25, 0, 0), "net cost")
    require(sum(e["event"] == "queued" and e["actor"] == producer.id and e["item"] == order.item
                and tuple(e["cost"]) == cost for e in events) == 1, "charge")
    return dict(tick=world.tick, before=stock, after=tuple(p.stock), cost=cost)


def segment(w, policy, until, extra):
    states, paid, completed, seen = [], [], [], []
    orders, attempts = Counter(), 0
    balance = None
    for t in range(w.tick, until):
        start = len(w.events)
        if t % 2 == 0:
            first = opponent(t, extra)
            view = w.observe(2)
            batch = tuple(policy(view))
            army = [o for o in batch if o.verb == "train" and o.item != "villager"]
            attempts += sum(v == "train" and item == "1741" for v, item, _ in policy.blocked)
            scouts = sum(u.owner == 1 and u.kind == "scout" for u in view.visible)
            info = (scouts, policy.strategic.get(214), policy.goals.get(174), policy.goals.get(38))
            if not seen or seen[-1][1:] != info:
                seen.append((t, *info))
            before = tuple(w.players[2].stock)
            food = w.players[1].stock[0]
            receipts = w.issue({1: first, 2: batch})
            require(not any(r[2] for r in receipts), "unexpected rejection")
            policy.acknowledge(t, tuple(r for r in receipts if r[0] == 2))
            if any(o.verb == "train" for o in first):
                require(food-w.players[1].stock[0] == 80, "opposing scout payment")
                orders["scouts"] += 1
            if t == 3312:
                balance = (before, tuple(policy.state.memory["escrow"]))
            if army:
                require(len(army) == 1, "extra order")
                paid.append(payment(w, army[0], before, w.events[start:], receipts))
        w.step()
        for e in w.events[start:]:
            if e["event"] == "trained":
                unit = w.units[e["target"]]
                require((unit.owner, unit.kind) == (e["owner"], e["kind_name"]) and not unit.builders_needed,
                        "new unit")
                completed.append((w.tick, unit.owner, unit.kind, unit.id))
        audit(w)
        require(w.tick == t+1 and w.outcome is None, "incomplete branch")
        states.append((w.checksum(), machine_digest(policy)))
    summary = dict(paid=paid, completed=completed, counts=seen, attempts_1741=attempts,
                   scout_orders=orders["scouts"], balance=balance, sequence=digest(states))
    return summary, states


def check_case(report, extra):
    require(report["scout_orders"] == extra and report["balance"] == ((210, 30, 260, 150), (0,)*4),
            "unmatched buyer balance")
    expected = [(SPLIT, 2, 2, 0, 1)]
    if extra:
        expected.extend([(2986, 3, 3, 0, 1), (3036, 3, 3, 1, 1)])
    if extra == 2:
        expected.append((3128, 4, 4, 1, 1))
    require(report["counts"] == expected, "unexpected scout or production decision")
    require([row["tick"] for row in report["paid"]] == ([3312, 3356] if extra else []), "production orders")
    recruits = [r for r in report["completed"] if r[1] == 2]
    require(recruits == ([(3356, 2, "spearman", actor(2, 30))] if extra else []), "incomplete response")


def contrast(game):
    """Fork in memory and keep the registered match and its point intact."""
    require(game.world.tick == START, "wrong fork tick")
    point = freeze_research(game)
    world, ai = game.world.fork(), deepcopy(game.s.controllers[2])
    prefix, _ = segment(world, ai, SPLIT, 0)
    require(not prefix["paid"] and prefix["scout_orders"] == 1
            and prefix["completed"] == [(SPLIT, 1, "scout", actor(1, 28))], "opening intervention")
    outcomes = []
    control = None
    for extra in (0, 1, 2):
        branch = world.fork()
        result, sequence = segment(branch, deepcopy(ai), END, extra)
        check_case(result, extra)
        if not extra:
            control = sequence
        else:
            diff = next((i for i, (a, b) in enumerate(zip(control, sequence), SPLIT+1) if a[1] != b[1]), None)
            require(diff == 2987 and branch.units[actor(2, 30)].kind == "spearman", "observer boundary")
        outcomes.append(result)
    require(freeze_research(game) == point, "fork mutated original")
    return dict(prefix=prefix, outcomes=outcomes, start=START, split=SPLIT, end=END)
