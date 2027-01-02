"""Offline checks of Standard orders. Restricted to registered Britons openings.

The longer check runs through the first barracks. Optional controls vary the
opponent of seat two on separate forks. No scripts or saves are exported.
"""
from argparse import ArgumentParser
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
from math import dist
import os
from unittest.mock import patch

from sim.economy import audit
from sim.per.host_economy import Economy
from sim.per.host_points import rounded
from sim.per.host_restart import machine_digest
from sim.rules import digest
from tools import standard_probe as probe
from tools import standard_response as response
from tools.behavior_profile import build_research, freeze_research, restore_research, validate_research

SHORT = 720
BARRACKS = 2640
SEATS = (1, 2)
CARRIER = "placement:local-wood-builder"


def opening(pair, ai, local):
    seat = dict(ai="p", civ="britons", age=1, difficulty="standard")
    cfg = dict(mode="match", limit_s=5400, seed=771, terrain="open", spacing=45, cap=100,
               wildlife=False, seats=[seat.copy(), seat.copy()])
    game = build_research(cfg, pair, variant="baseline", trace=True, script_lumber_builders=local,
                          scripts={"p": replace(ai, approximate=True, gather=False)})
    probe.require(game.world.hz == 2 and game.s.periods == {1: 2, 2: 2}, "clock")
    for k, c in game.s.controllers.items():
        probe.require(c.allow_approximate and c.shares_only and c.catalog.inventory is not None
                      and {d for d in c.script.defines if d.startswith("difficulty-")} == {"difficulty-easy"}
                      and {"briton-civ", f"up-player-{k}"} <= set(c.script.defines), "seat configuration")
        view = game.world.observe(k)
        probe.require(c.catalog.inventory.classify(1741, view) == "off-tree", "roster")
    return game


def watch(request, counts):
    """Check for a hidden reservation even when the controller submits no order."""
    def observed(service, frame, verb, code, **kwargs):
        if verb != "train" or code != 1741 or kwargs.get("check"):
            return request(service, frame, verb, code, **kwargs)
        bank = service.bank

        def held():
            return tuple(bank.budget), tuple(service.escrow), tuple(bank.sent.items()), bank.used, bank.items.copy()

        state = held()
        rejected = len(bank.failures)
        result = request(service, frame, verb, code, **kwargs)
        probe.require(not result and held() == state and len(bank.failures) == rejected+1
                      and bank.failures[-1] == ("train", "1741", "unit_off_tree"), "off-tree reservation")
        counts[service.view.owner] += 1
        return result
    return observed


def edge(game):
    return game.world.checksum(), *(machine_digest(game.s.controllers[k]) for k in SEATS)


def wood(view, types):
    nodes = [n[2] for n in view.resources if n[1] == "wood" and n[3]]
    sites = [u.pos for u in view.own if u.finished and "wood" in types[u.kind].accepts]
    return min((rounded(dist(a, b)) for a in nodes for b in sites), default=-1)


def measure(game, fresh, local, ticks, *, with_response=False):
    w = game.world
    denied, reported, carriers = Counter(), Counter(), Counter()
    camps = {k: Counter(paid_wood=0, refund_wood=0, constructed=0, build_cancelled=0) for k in SEATS}
    second = Counter(decisions=0, off_tree=0, army_orders=0)
    first_barracks = None
    sequence = sha256()
    boundaries = {}
    resume = None
    branches = None
    for t in range(ticks):
        if t == 400:
            point = freeze_research(game)
            try:
                restore_research(point, fresh(not local))
            except ValueError as exc:
                probe.require("point and match do not agree" in str(exc), "unexpected restore refusal")
            else:
                raise probe.CheckFailed("mixed lumber setting")
            resume = restore_research(point, fresh(local))
        if with_response and t == response.START:
            branches = response.contrast(game)
        start = len(w.events)
        with patch.object(Economy, "request", watch(Economy.request, denied)):
            game.advance(1)
        probe.require(not game.error and w.tick == t+1, f"stopped at {t}")
        audit(w)
        current = edge(game)
        sequence.update("".join(current).encode())
        if w.tick in (400, 401):
            boundaries[w.tick] = sequence.hexdigest()
        if resume is not None:
            resume.advance(1)
            probe.require(not resume.error and edge(resume) == current, f"replay at {t}")
            if w.tick == 414:
                probe.require(freeze_research(game) == freeze_research(resume), "full replay state")
                resume = None
        if t % 2 == 0:
            for k, c in game.s.controllers.items():
                refused = sum(verb == "train" and code == "1741" for verb, code, _ in c.blocked)
                reported[k] += refused
                carriers[k] += c.approximation_counts.get(CARRIER, 0)
                if k == 2 and first_barracks is not None:
                    second["decisions"] += 1
                    second["off_tree"] += refused
                    second["army_orders"] += sum(o.verb == "train" and o.item != "villager" for o in c.orders)
        for e in w.events[start:]:
            kind = e["event"]
            if kind == "foundation":
                u = w.units[e["actor"]]
                if u.kind == "lumber_camp":
                    probe.require(tuple(e["cost"]) == w.players[u.owner].types[u.kind].cost, "camp price")
                    camps[u.owner]["paid_wood"] += e["cost"][1]
            elif kind in ("build_cancelled", "constructed"):
                k = e["owner"]
                if e["kind_name"] == "lumber_camp":
                    camps[k][kind] += 1
                    camps[k]["refund_wood"] += e.get("refund", (0, 0, 0, 0))[1]
                if k == 2 and kind == "constructed" and e["kind_name"] == "barracks" and first_barracks is None:
                    first_barracks = w.tick
    probe.require(all(denied[k] == reported[k] > 0 and game.decisions[k] == ticks//2 for k in SEATS),
                  "missing rejection or decisions")
    probe.require(bool(sum(carriers.values())) == local and resume is None, "treatment coverage")
    probe.require(all(camps[k]["constructed"] for k in SEATS), "camp coverage")
    if ticks == BARRACKS:
        probe.require(first_barracks is not None and second["decisions"] and second["off_tree"], "barracks coverage")
    players = []
    for k in SEATS:
        view = w.observe(k)
        p = w.players[k]
        players.append(dict(seat=k, off_tree=reported[k], carrier_uses=carriers[k], camps=dict(camps[k]),
                            distance=wood(view, p.types), delivered=p.totals.get("delivered", [0]*4),
                            spent=p.totals.get("spent", [0]*4), refunds=p.totals.get("refund", [0]*4),
                            world_rejections=game.failed[k]))
    probe.require(with_response == (branches is not None), "missing response")
    return dict(players=players, response=branches, checkpoint=400, resume_ticks=14, cross_restore_refused=True,
                sequence=sequence.hexdigest(), boundaries=boundaries,
                seat2_barracks=first_barracks, seat2_after_barracks=dict(second))


def run(args):
    pair, ai, tree = probe.inputs()

    def fresh(local):
        return opening(pair, ai, local)

    ticks = BARRACKS if args.barracks or args.response else SHORT
    game = fresh(args.lumber_builders)
    spec = dict(schema="sim.standard.window.v1", package=tree, ticks=ticks,
                experiment=digest(validate_research(game)), local=args.lumber_builders,
                calibrated=False, training_eligible=False)
    if args.response:
        spec.update(response=[response.START, response.SPLIT, response.END])
    record = dict(identity=spec, binding=digest(spec), identified_only=args.identify,
                  calibrated=False, training_eligible=False)
    if not args.identify:
        probe.pin(os.environ["EXPECTED_STANDARD_WINDOW_ID"], record["binding"], "window identity")
        report = measure(game, fresh, args.lumber_builders, ticks, with_response=args.response)
        record.update(report)
    return record


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--identify", action="store_true", help="no scans, print proposed binding")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--lumber-builders", action="store_true", help="opt in for the 360 second wood experiment")
    mode.add_argument("--barracks", action="store_true", help="extend the control only to 1320 seconds")
    mode.add_argument("--response", action="store_true", help="barracks run plus isolated opponent controls")
    try:
        result = run(parser.parse_args(argv))
    except Exception as exc:
        result = dict(training_eligible=False, calibrated=False,
                      error=str(exc) if isinstance(exc, probe.CheckFailed) else "input or execution")
        print(json.dumps(result, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
