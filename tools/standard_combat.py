"""Paired Standard games using registered offline inputs.

The default is a mirror. A separate control puts a built-in rush opponent
in seat one. Keep the official script on approximate SHARES in both cases.
No score tiebreak, injected orders, script source or private replay output.
"""
from argparse import ArgumentParser
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
import os
import time

from sim import accounting, combat
from sim.economy import audit
from sim.per.host_restart import machine_digest
from sim.posture import eligible
from sim.rules import digest
from tools import standard_probe as sp
from tools.behavior_profile import build_research, freeze_research, restore_research, validate_research


ARMS = ("before", "march", "guard", "combat", "observations", "combined", "farms", "groups")


def new(pair, package, arm, seed, *, control=False, rush=False):
    sp.require(arm in ARMS, "unknown experiment")
    seat = dict(ai="p", civ="britons", age=1, difficulty="moderate" if control else "standard")
    cfg = dict(mode="match", seed=seed, terrain="open", spacing=45, cap=100, limit_s=5400, wildlife=False,
               seats=[seat.copy(), seat.copy()])
    if rush:
        cfg["seats"][0] = dict(ai="builtin", strategy="rush", difficulty="standard", civ="britons", age=1)
    opts = dict(posture=True)
    if arm == "groups":
        # Preserve the farms case and add only the registered military group settings.
        opts.update(script_groups=True, script_priority_defaults=True)
    if arm in ("farms", "groups"):
        # Compare directly to combat. No automatic reseeding or idle-farm override.
        opts["script_farm_counts"] = True
    if arm in ("combat", "combined", "march", "farms", "groups"):
        opts["return_fire"] = True
    if arm in ("combat", "combined", "guard", "farms", "groups"):
        opts.update(building_guard=True, castle_retarget=True)
    if arm in ("observations", "combined"):
        opts.update(script_focus_zero_status=True, script_enemy_population=True, script_seen_unit_count=True)
    return build_research(cfg, pair, variant="baseline", scripts={"p": replace(package, approximate=True, gather=False)},
                          trace=True, **opts)


def check(game, *, rush=False):
    w = game.world
    scripts = {2} if rush else {1, 2}
    sp.require(w.tick == 0 and set(game.s.scripts) == scripts, "fresh script match required")
    if rush:
        sp.require(game.s.configuration.strategies[0] == "rush", "wrong built-in opponent")
    sp.require(w.hz == 2 and game.s.periods == {1: 12 if rush else 2, 2: 2} and w.limit == 10800
               and w.victory == "conquest" and w.systems.endgame.config["time"]["tiebreak"] == "timeout",
               "unexpected match rules")
    for k in (1, 2):
        view = w.observe(k)
        sp.require(view.pop == 4 and view.age == 1 and view.civ == "britons"
                   and view.stock == (200, 200, 100, 150), "wrong opening")
        if k not in scripts:
            continue
        c = game.s.controllers[k]
        sp.require(c.allow_approximate and c.shares_only and c.catalog.inventory is not None
                   and {d for d in c.script.defines if d.startswith("difficulty-")} == {"difficulty-easy"}
                   and {"briton-civ", f"up-player-{k}"} <= set(c.script.defines)
                   and c.catalog.inventory.classify(1741, view) == "off-tree", "unexpected Standard inputs")
    name = validate_research(game)
    sp.require(name["training_eligible"] is False and name["calibrated"] is False, "research identity")
    return digest(name)


def boundary(game):
    return [game.world.checksum(), *(machine_digest(game.s.controllers[k]) for k in sorted(game.s.scripts))]


def emit(**row):
    print(json.dumps(row, sort_keys=True, separators=(",", ":")), flush=True)


def opportunities(w, recruits, items):
    """Count fielded recruits before each tick. In range does not guarantee a shot."""
    # Observe exactly the sight used by the next step. Do not add hidden contacts
    # or treat a remembered building as proof that there is a live target.
    if not recruits:
        return
    w._refresh()
    for uid in sorted(recruits):
        u = w.units.get(uid)
        if u is None or u.inside or w.players[u.owner].defeated:
            continue
        owner = u.owner
        counters = items[owner]
        counters["new/field_ticks"] += 1
        foes = [w.units[i] for i in w.players[owner].visible if not w.allied(owner, w.units[i].owner)]
        if foes:
            counters["new/visible_ticks"] += 1
        if any(combat.can_fire(u, target, w.spec(u), w.spec(target)) for target in foes):
            counters["new/range_ticks"] += 1


def scan_counts(policy, counters):
    """Only end-of-scan values. These do not describe intermediate writes or prove affordability."""
    view = policy.last_view
    foes = [u for u in view.visible if u.owner in view.active_players and u.owner not in view.allies]
    counters["scans"] += 1
    counters["enemy_visible"] += bool(foes)
    counters["max_seen_scouts"] = max(counters["max_seen_scouts"], sum(u.kind == "scout" for u in foes))
    counters["max_sn214"] = max(counters["max_sn214"], policy.strategic.get(214, 0))
    counters["train_1741_off_tree"] += sum(tuple(row) == ("train", "1741", "unit_off_tree")
                                          for row in policy.blocked)
    for g in (38, 169, 170, 174, 175, 179, 180):
        counters[f"positive_goal_{g}"] += int(policy.goals.get(g, 0) > 0)
    # A coarse observation filter for the registered Britons opening. Concurrent
    # orders and escrow can still preclude training on a particular scan.
    if (any(u.kind == "barracks" and u.finished and not u.queue for u in view.own)
            and view.pop < view.limit and view.stock[0] >= 35 and view.stock[1] >= 25):
        counters["barracks_and_stock"] += 1
        counters["barracks_stock_goal_174"] += int(policy.goals.get(174, 0) > 0)


class Evidence:
    """Count post-opening military separately from the starting scouts and buildings."""

    def __init__(self, w):
        self.kinds = {u.id: u.kind for u in w.units.values()}
        self.recruits = set()
        self.items = {k: Counter() for k in w.players}
        self.scans = {k: Counter() for k in w.players}
        self.blocked = {k: Counter() for k in w.players}
        self.features = {k: Counter() for k in w.players}
        self.first = {}
        self.special = Counter()

    def scans_at(self, game, tick):
        for k in game.s.scripts:
            policy = game.s.controllers[k]
            if policy.last_view and policy.last_view.tick == tick:
                scan_counts(policy, self.scans[k])
                self.blocked[k].update(str(row[-1]) for row in policy.blocked)
                self.features[k].update({key: n for key, n in policy.approximation_counts.items()
                                         if key in ("player:focus-zero-status", "population:enemy-total",
                                                    "count:seen-unit-handles", "farm:spent-counts-v1",
                                                    "groups:group", "groups:now", "groups:attack-now", "groups:town")})

    def settle(self, w, events, spent):
        accepted = Counter((e["owner"], e["actor"], e["verb"], e["item"])
                           for e in events if e["event"] == "accepted")
        charges = {k: [0] * 4 for k in w.players}
        for e in events:
            tag, uid = e["event"], e["actor"]
            owner = e.get("owner") or (uid >> 32)
            if tag == "spawn":
                self.kinds[uid] = e["kind_name"]
            if owner not in w.players:
                continue
            types, counts = w.players[owner].types, self.items[owner]
            if tag in ("queued", "foundation", "repair_paid", "reseeding"):
                for i, x in enumerate(e["cost"]):
                    charges[owner][i] += x
            if tag == "queued" and e["item"] in types and eligible(types[e["item"]]):
                name, cost = e["item"], tuple(e["cost"])
                sp.require(accepted[owner, uid, "train", name] == 1 and any(cost)
                           and cost == types[name].cost, "missing military order or price mismatch")
                counts["paid/" + name] += 1
                self.first.setdefault(f"paid/{owner}", [e["tick"], name, cost])
            elif tag == "trained":
                name, unit = e["kind_name"], w.units.get(e["target"])
                sp.require(unit and (unit.owner, unit.kind) == (owner, name), "training output")
                if eligible(types[name]):
                    self.recruits.add(unit.id)
                    self.first.setdefault(f"trained/{owner}", [w.tick, name])
                    counts["trained/" + name] += 1
                else:
                    counts["civilian/" + name] += 1
            elif tag in ("fire", "damage") and e.get("damage", 1) > 0:
                if e["target"] >> 32 in w.players and e["target"] >> 32 != owner:
                    kind = self.kinds.get(uid)
                    spec = types.get(kind)
                    source = ("building" if spec and spec.footprint else
                              "army" if spec and eligible(spec) else "other")
                    counts[f"{tag}/{source}"] += e.get("damage", 1)
                    if uid in self.recruits:
                        counts["new/" + tag] += e.get("damage", 1)
                    if e["target"] in self.recruits:
                        self.items[e["target"] >> 32]["new/incoming_" + tag] += e.get("damage", 1)
                    self.first.setdefault(f"{tag}/{source}/{owner}", [w.tick, kind])
            elif tag == "accepted":
                if e["verb"] in ("attack", "assault", "patrol"):
                    counts["command/" + e["verb"]] += 1
                if uid in self.recruits:
                    counts["new/command/" + e["verb"]] += 1
            elif tag == "rallied" and uid in self.recruits:
                counts["new/rally/" + e["verb"]] += 1
            elif tag == "constructed":
                counts["built/" + e["kind_name"]] += 1
            elif tag in ("move_return_fire", "guard_resumed"):
                key = e.get("reason", tag)
                self.special[key] += 1
                self.first.setdefault(key, [w.tick, self.kinds.get(uid)])
        for k, costs in charges.items():
            actual = w.players[k].totals.get("spent", (0,) * 4)
            sp.require([x - y for x, y in zip(actual, spent[k])] == costs, f"spending at tick {w.tick}")


def play(game, fresh, *, progress, record=None):
    w = game.world
    resume = None
    aggregate = sha256()
    probes = {}
    evidence = Evidence(w)
    past = {}
    started = time.monotonic()
    prefix = sha256()
    while not game.closed:
        t = w.tick
        if t == 294:
            point = freeze_research(game)
            resume = restore_research(point, fresh())
        opportunities(w, evidence.recruits, evidence.items)
        i = len(w.events)
        prev = {k: tuple(p.totals.get("spent", (0, 0, 0, 0))) for k, p in w.players.items()}
        game.advance(1)
        sp.require(not game.error and w.tick == t + 1, f"driver failed at tick {t}")
        audit(w)
        events = w.events[i:]
        if resume is not None:
            resume.advance(1)
            sp.require(not resume.error and boundary(resume) == boundary(game), f"resume mismatch at {w.tick}")
            if w.tick == 306:
                sp.require(freeze_research(game) == freeze_research(resume), "complete point mismatch")
                resume = None
                probes["restored"] = [294, 306]
        evidence.scans_at(game, t)
        evidence.settle(w, events, prev)
        # Bind event order and stock without serializing the scripts or their source.
        row = (w.tick, [tuple(p.stock) + (p.pop, p.age) for p in w.players.values()], events)
        line = json.dumps(row, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        aggregate.update(line)
        if record is not None:
            record.write(line)
        if w.tick <= 30 or w.tick % 600 == 0 or game.closed:
            edge = boundary(game)
            prefix.update("".join(edge).encode())
            if len(past) < 2 or w.tick % 600 == 0 or game.closed:
                past[w.tick] = edge
        if progress and (w.tick in (30, 306) or w.tick % 600 == 0):
            emit(tick=w.tick, ages=[p.age for p in w.players.values()], population=[p.pop for p in w.players.values()],
                 trained=[sum(n for k, n in cs.items() if k.startswith("trained/")) for cs in evidence.items.values()],
                 damage=w.counts["damage"], special=dict(evidence.special), seconds=round(time.monotonic() - started, 2))
    sp.require(w.outcome and not game.interventions and resume is None, "unfinished or edited match")
    report = accounting.summarize(w)["reconciliation"]
    sp.require(all(evidence.scans[k]["scans"] == game.decisions[k] for k in game.s.scripts), "scan count")
    end = w.systems.endgame
    survivors = {k: Counter(u.kind for u in w.units.values()
                            if u.owner == k and end._alive(w, u, end.mode(w))) for k in w.players}
    result = dict(tick=w.tick, outcome=w.outcome, reason=end.reason, counts=dict(w.counts),
                  survivors=survivors, defeats=end.defeats,
                  deliveries=[p.totals.get("delivered", []) for p in w.players.values()],
                  spent=[p.totals.get("spent", []) for p in w.players.values()],
                  stocks=[p.stock for p in w.players.values()], age=[p.age for p in w.players.values()],
                  pop=[p.pop for p in w.players.values()], decisions=game.decisions, rejections=game.failed,
                  items=evidence.items, scans=evidence.scans, features=evidence.features, first=evidence.first,
                  blocked=evidence.blocked, special=evidence.special, reconciled=report["ok"], checks=report["checks"],
                  error_codes=sorted({e["code"] for e in report["errors"]}),
                  boundaries=past, sampled_digest=prefix.hexdigest(), trace=aggregate.hexdigest(), **probes)
    return result


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--arm", required=True, choices=ARMS)
    parser.add_argument("--seed", required=True, type=int, choices=(771, 772))
    parser.add_argument("--rush", action="store_true", help="use the built-in rush plan for seat one only")
    parser.add_argument("--identify", action="store_true", help="print the proposed input ID without starting play")
    parser.add_argument("--progress", action="store_true", help="also print periodic, aggregate status rows")
    args = parser.parse_args(argv)
    tag = dict(arm=args.arm, seed=args.seed, rush=args.rush, difficulty="standard", approximate=True,
               training_eligible=False, calibrated=False)
    try:
        pair, package, _ = sp.inputs()

        def fresh():
            return new(pair, package, args.arm, args.seed, rush=args.rush)

        game = fresh()
        identity = check(game, rush=args.rush)
        if args.identify:
            emit(**tag, identity=identity)
            return 0
        sp.pin(os.environ.get("EXPECTED_STANDARD_COMBAT_ID"), identity, "unapproved setup")
        result = play(game, fresh, progress=args.progress)
        emit(**tag, identity=identity, summary=result)
        return 0 if result["reconciled"] else 1
    except Exception as exc:
        # Input exceptions can contain private filenames and script excerpts.
        emit(**tag, error=str(exc) if isinstance(exc, sp.CheckFailed) else "input or execution")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
