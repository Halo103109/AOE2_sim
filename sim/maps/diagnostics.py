"""Drive exactly the Studio room from the local command line, including paired saves."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from math import dist

from ..economy import audit
from ..rules import RESOURCES
from ..studio.archive import Store
from ..studio.branch import freeze
from ..studio.room import Room
from .fog import terrain
from .projection import canonical
from .setup import lobby


def controls(doc, args):
    cfg = lobby(doc, args.identity, seed=args.seed, limit_s=args.limit_s, reverse=args.reverse,
                acknowledge=args.ack_diagnostic)
    seats = cfg["seats"]
    for option, field in ((args.ai, "ai"), (args.strategy, "strategy"), (args.civs, "civ")):
        if option is None:
            continue
        values = option.split(",")
        if len(values) != len(seats):
            raise ValueError(f"需要 {len(seats)} 个以逗号分隔的席位值")
        for s, v in zip(seats, values):
            if v:
                s[field] = v
    for option, field, label in ((args.wood_scout, "woodScout", "寻林"),
                                 (args.food_scout, "foodScout", "寻食")):
        if option is None:
            continue
        try:
            selected = [int(k) for k in option.split(",")]
        except ValueError:
            raise ValueError(f"请用逗号分隔需要{label}的内置 AI 席位编号") from None
        if len(set(selected)) != len(selected) or any(not 1 <= k <= len(seats) for k in selected):
            raise ValueError(f"{label}席位重复或超出地图范围")
        for k in selected:
            seats[k-1][field] = True
    if args.swap:
        pair = tuple(int(k)-1 for k in args.swap.split(","))
        if len(pair) != 2 or len(set(pair)) != 2 or not all(0 <= i < len(seats) for i in pair):
            raise ValueError("换边应指定两个不同的席位")
        left, right = pair
        a, b = seats[left], seats[right]
        for k in ("ai", "strategy", "difficulty", "woodScout", "foodScout"):
            x, y = a.pop(k, None), b.pop(k, None)
            if x is not None:
                b[k] = x
            if y is not None:
                a[k] = y
    return cfg


def _contacts(view):
    """A visible ally is a contact, not a sighting of the enemy."""
    allied = sum(u.owner in view.allies for u in view.visible)
    return dict(resources=len(view.resources), allied=allied, enemies=len(view.visible) - allied)


def _record_policy(row, policy, tick):
    """Read the just completed PER scan. Neither fields nor script text enter the replay."""
    if policy.blocked:
        row["policyBlocks"] += len(policy.blocked)
        if row["firstPolicyBlock"] is None:
            op, item, reason = policy.blocked[0]
            row["firstPolicyBlock"] = dict(tick=tick, op=op, item=item, reason=reason)
    if policy.approximation_counts:
        row["approximateCalls"] += sum(policy.approximation_counts.values())
        for code in ("order:fixed-tree-edge", "order:fixed-tree-stall",
                     "order:fixed-tree-rally", "order:fixed-forest-detour"):
            if code in policy.approximation_counts:
                row["forestMoves"][code] += policy.approximation_counts[code]
        if row["firstApproximation"] is None:
            code = next(iter(policy.approximation_counts))
            row["firstApproximation"] = dict(tick=tick, code=code, rule=policy.first_approximation[code])


def _record_economy(scans, event, before):
    """Separate requests from physical deposits. Only the local referee sees this.

    Work happens before casualties and conversions in the same tick. Read the
    worker's seat and return flag at the beginning of the tick, including on
    the first tick after restoring a branch. A drop request is not a credit.
    """
    if event["event"] == "accepted":
        row = scans[event["owner"]]
        row["acceptedByVerb"][event["verb"]] += 1
        if event["verb"] == "drop" and before[event["actor"]][2]:
            row["dropsAlreadyReturning"] += 1
    elif event["event"] == "delivery":
        row = scans[before[event["actor"]][0]]
        kind, amount = event["resource"], event["amount"]
        row["deliveryEvents"][kind] += 1
        row["delivered"][RESOURCES.index(kind)] += amount
        if row["firstDelivery"] is None:
            row["firstDelivery"] = dict(tick=event["tick"], resource=kind, amount=amount)
        row["lastDeliveryTick"] = event["tick"]


class _Movement:
    """One referee-only interval. No public handles or source coordinates leave the sampler."""

    def __init__(self):
        self.orders = Counter()
        self.distance = Counter()
        self.moved = {}

    def command(self, event):
        # An accepted negative actor is a seat-local livestock handle. It is
        # not a node id and is never used to look up or count an animal.
        if event["event"] == "accepted" and event["verb"] == "move":
            kind = "livestock" if event["actor"] < 0 else "units"
            self.orders[event["owner"], kind] += 1

    def step(self, seat, kind, uid, length):
        key = seat, kind
        if key not in self.moved:
            self.moved[key] = set()
        self.moved[key].add(uid)
        self.distance[key] += length

    def row(self, seat):
        return {kind: dict(orders=self.orders[seat, kind],
                           moved=len(self.moved.get((seat, kind), ())),
                           distance=round(self.distance[seat, kind], 3))
                for kind in ("units", "livestock")}


def _herd_positions(w):
    if not w.livestock:
        return {}
    return {uid: (a.keeper, w.nodes[uid].pos) for uid, a in w.livestock.animals.items()
            if a.live and a.keeper}


def _record_herds(w, previous, *windows):
    # Capture can change ownership at the end of the step. Use the keeper
    # from the beginning of the step, also on the first tick after a branch.
    for uid, (keeper, origin) in previous.items():
        length = dist(origin, w.nodes[uid].pos)
        if length > 0:
            for window in windows:
                window.step(keeper, "livestock", uid, length)
    return _herd_positions(w)


def _block_stats():
    return dict(events=0, byKind=Counter(), byDestination=Counter(), byOrder=Counter(),
                sharedMove=dict(events=0, groups=0, maxActors=0), returning=0, first=None)


def _record_block(event, before, controllers, *windows, receipt=None):
    """Describe a failed path query, never the cause or a period of inactivity.

    Sample the seat's terrain memory at the end of the step. In particular,
    do not use the world's forest, a target id or an opponent's knowledge.
    The actor may have changed hands or died. No pre-step seat means no
    attribution, even when an id exists at the end of the step.
    """
    prior = before.get(event.get("actor"))
    if prior is None or prior[0] not in windows[0]["seats"]:
        for window in windows:
            window["unassigned"] += 1
        return
    seat, _, returning, kind = prior[:4]
    grid = terrain(controllers[seat])
    goal = event.get("destination")
    category = "unavailable"
    reason = "other"
    if grid.contains(goal):
        if receipt == (seat, "move"):
            reason = "newMove"
        elif receipt is None and prior[6] and prior[6][:2] == tuple(goal):
            reason = "samePointRetry"
        x, y = map(int, goal)
        if grid.explored[y][x] != "1":
            category = "unexplored"
        elif (x, y) in grid.forest:
            category = "knownTree"
        else:
            category = "exploredOther"
    for window in windows:
        row = window["seats"][seat]
        row["events"] += 1
        row["byKind"][kind] += 1
        row["byDestination"][category] += 1
        row["byOrder"][reason] += 1
        row["returning"] += int(bool(returning))
        if row["first"] is None:
            row["first"] = dict(tick=event["tick"], kind=kind, destination=category,
                                returning=bool(returning))
    if reason != "other":
        return seat, event["tick"], tuple(goal)


def _record_blocks(batch, before, controllers, *windows):
    """Count repeated paths separately from new move orders in this step.

    A move receipt is dated at the start of the step. Failed paths are dated
    after advancing the clock. Never carry a per-run history across a save.
    Group only moves with the same seat, failure tick and exact endpoint.
    """
    failures = [e for e in batch if e["event"] == "blocked"]
    if not failures:
        return
    # Settings are independent of a mobile unit's task (World._setting).
    # A stance receipt can follow a move receipt or arrive during a retry.
    receipts = {(e.get("actor"), e["tick"] + 1): (e["owner"], e["verb"])
                for e in batch if e["event"] == "accepted"
                and e["verb"] not in ("stance", "hold_inside", "rally")}
    groups = {}
    for e in failures:
        uid = e.get("actor")
        receipt = receipts.get((uid, e["tick"]))
        key = _record_block(e, before, controllers, *windows, receipt=receipt)
        if key is not None:
            groups.setdefault(key, Counter())[uid] += 1
    for (seat, _, _), actors in groups.items():
        if len(actors) < 2:
            continue
        for window in windows:
            group = window["seats"][seat]["sharedMove"]
            group["events"] += sum(actors.values())
            group["groups"] += 1
            group["maxActors"] = max(group["maxActors"], len(actors))


def _block_window(players):
    return dict(unassigned=0, seats={k: _block_stats() for k in players})


def _unit_before_tick(unit):
    # A builder can finish the target or a garrison can empty during the
    # same step. Keep only immutable values, never a live Unit reference.
    blocked_move = unit.path_goal if unit.blocked and unit.order.verb == "move" and not unit.path else ()
    return (unit.owner, unit.pos, unit.returning, unit.kind, unit.builders_needed, unit.capacity_used,
            blocked_move)


def _record_rejection(row, event, before):
    row["rejected"] += 1
    if row["firstRejection"] is None:
        row["firstRejection"] = {k: event.get(k) for k in ("tick", "verb", "item", "point", "reason")}
    if event["verb"] != "board":
        return
    row["boardRejections"] += 1
    if row["firstBoardRejection"] is not None:
        return
    detail = dict(tick=event["tick"], reason=event["reason"])
    row["firstBoardRejection"] = detail
    # Never identify a guessed id or expose a foreign unit's position.
    for role in ("actor", "target"):
        uid = event.get(role)
        prior = before.get(uid)
        if prior is None or prior[0] != event["owner"]:
            continue
        _, pos, _, kind, remaining, used = prior[:6]
        detail[role] = dict(id=uid, kind=kind, pos=pos)
        if role == "target":
            detail[role].update(buildersNeeded=remaining, capacityUsed=used)


class _RequestedPoint:
    """Reserve one exact CLI checkpoint alongside Studio's periodic samples.

    Studio thins intermediate rows as a replay grows. An off-stride sample
    requested for a suffix comparison must survive both that thinning and
    Room.save()'s final capture. Charge its bytes and slot to the same budget.
    """
    def __init__(self, points, battle):
        tick = battle.world.tick
        if points.rows and points.rows[-1].tick == tick:
            self.request = points.rows.pop()
        else:
            self.request = freeze(battle)
        self.periodic = points
        points.budget -= len(self.request.blob)
        points.limit -= 1
        if not points.rows or points.limit < 1 or points.budget < len(points.rows[0].blob):
            raise ValueError(f"第 {tick} 拍的指定恢复点和起点超出保存预算")

    def capture(self, battle, force=False):
        self.periodic.capture(battle, force)

    @property
    def rows(self):
        other = self.periodic
        rows = other.rows
        if len(rows) > other.limit or sum(len(p.blob) for p in rows) > other.budget:
            # The periodic buffer may retain two mandatory endpoints, even
            # if they alone exceed its budget. Never publish a partial pair.
            raise ValueError(f"第 {self.request.tick} 拍的指定恢复点与首尾状态超出保存预算")
        return sorted([*rows, self.request], key=lambda p: p.tick)

    @property
    def ticks(self):
        return [p.tick for p in self.rows]


def run(maps, scripts, args):
    if not args.ack_diagnostic:
        raise ValueError("仅用于未标定的本机诊断，请查看差异后添加 --ack-diagnostic")
    room = Room({"match": maps.profile}, Store(args.data_dir), scripts, maps=maps)
    if args.command == "play":
        cfg = controls(maps.get(args.identity), args)
        room.command(dict(id=1, op="load", config=cfg))
    else:
        with room.store.points(args.replay) as (_, body):
            if "mapKey" not in body["config"]:
                raise ValueError("这不是地图库诊断局")
        room.command(dict(id=1, op="branch", replay=args.replay, tick=args.from_tick))
    battle = room.battle
    w = battle.world
    if not 1 <= args.ticks <= w.limit-w.tick:
        raise ValueError(f"请求拍数应在 1 到 {w.limit-w.tick} 之间")
    at = w.tick
    if args.checkpoint is not None and not at < args.checkpoint < at+args.ticks:
        raise ValueError("恢复点必须在此次运行的起止拍之间")
    before = {k: _unit_before_tick(u) for k, u in w.units.items()}
    opening = {k: tuple(p.totals.get("delivered", (0,) * len(RESOURCES))) for k, p in w.players.items()}
    herd_before = _herd_positions(w)
    movement = _Movement()
    suffix_movement = _Movement() if args.checkpoint else movement
    interval = sha256()
    # Hash the exact ordered events *after* the optional checkpoint. A separate
    # process resuming there can verify the same suffix without storing a trace.
    after = args.checkpoint or at
    event_log = sha256()
    traced, prefix = w.trace, len(w.events)
    checked = 0
    blocked_start = w.counts.get("blocked", 0)
    blocks = _block_window(w.players)
    suffix_blocks = _block_window(w.players)
    def explored(k):
        return sum(row.count("1") for row in terrain(battle.s.controllers[k]).explored)

    contact = {k: dict(**_contacts(w.observe(k)), explored=explored(k),
                       trees=len(terrain(battle.s.controllers[k]).forest))
               for k in w.players}
    # Only this invocation. Cumulative decisions, orders, rejected commands and
    # approximations below also include the prefix of a resumed match.
    scans = {k: dict(approximateCalls=0, policyBlocks=0, firstPolicyBlock=None,
                     firstApproximation=None, rejected=0, firstRejection=None,
                     boardRejections=0, firstBoardRejection=None,
                     acceptedByVerb=Counter(), dropsAlreadyReturning=0, firstDelivery=None,
                     lastDeliveryTick=None, deliveryEvents=Counter(), delivered=[0] * len(RESOURCES),
                     forestMoves=Counter(), blocked=blocks["seats"][k])
             for k in w.players}

    def sample(b):
        nonlocal checked, before, herd_before
        windows = (movement, suffix_movement) if w.tick > after and suffix_movement is not movement else (movement,)
        batch = w.events[prefix:]
        for k in b.s.scripts:
            if b.latest.get(k, {}).get("tick") == w.tick-1:
                _record_policy(scans[k], b.s.controllers[k], w.tick-1)
        for event in batch:
            _record_economy(scans, event, before)
            if event["event"] == "accepted":
                for window in windows:
                    window.command(event)
            if event["event"] == "rejected":
                _record_rejection(scans[event["owner"]], event, before)
        if w.tick > after:
            _record_blocks(batch, before, b.s.controllers, blocks, suffix_blocks)
            checked += len(batch)
            event_log.update(canonical([w.tick, batch]))
        else:
            _record_blocks(batch, before, b.s.controllers, blocks)
        # No diagnostic events/flags may enter a restore point or change a
        # Studio replay. Keep memory bounded by one tick, even for long games.
        del w.events[prefix:]
        w.trace = traced
        current = {}
        for uid, unit in w.units.items():
            step = dist(unit.pos, before[uid][1]) if uid in before else 0
            if step > 0 and not unit.inside:
                for window in windows:
                    window.step(unit.owner, "units", uid, step)
            current[uid] = _unit_before_tick(unit)
        before = current
        herd_before = _record_herds(w, herd_before, *windows)
        interval.update(canonical([w.tick, dict(w.counts)]))
        room.sample(b)
        if w.tick == args.checkpoint and not b.closed:
            room.points = _RequestedPoint(room.points, b)
        w.trace = True

    w.trace = True
    try:
        battle.advance(args.ticks, sampled=sample)
    finally:
        w.trace = traced
        del w.events[prefix:]
    if battle.error:
        raise ValueError(f"第 {w.tick} 拍对局中断 · {battle.error}")
    audit(w)
    counted = blocks["unassigned"] + sum(row["events"] for row in blocks["seats"].values())
    if counted != w.counts.get("blocked", 0) - blocked_start:
        raise ValueError("本段受阻记录与世界事件数不一致")
    if args.save:
        room.save()
        if room.save_error:
            raise ValueError(room.save_error)
    rows = {}
    for k, p in w.players.items():
        total = p.totals.get("delivered", (0,) * len(RESOURCES))
        if scans[k]["delivered"] != [v - u for v, u in zip(total, opening[k], strict=True)]:
            raise ValueError(f"席位 {k} 的交付事件与本段入账不一致")
        motion = scans[k]["movement"] = movement.row(k)
        if sum(v["orders"] for v in motion.values()) != scans[k]["acceptedByVerb"]["move"]:
            raise ValueError(f"席位 {k} 的移动命令分类与接收总数不一致")
        seat = battle.s.seats[k-1]
        rows[k] = dict(ai=seat["ai"], strategy=seat["strategy"], civ=seat["civ"], team=seat["team"],
                       age=p.age, units=dict(Counter(u.kind for u in w.units.values() if u.owner == k)),
                       script=battle.s.scripts.get(k), woodScout=seat.get("woodScout", False),
                       foodScout=seat.get("foodScout", False),
                       initialView=contact[k], interval=scans[k],
                       moved=motion["units"]["moved"], distance=motion["units"]["distance"],
                       stock=p.stock, totals=p.totals,
                       cargo=[sum(u.cargo for u in w.units.values() if u.owner == k and u.cargo_kind == kind)
                              for kind in RESOURCES],
                       explored=explored(k), knownTrees=len(terrain(battle.s.controllers[k]).forest),
                       orders=battle.orders[k], rejected=battle.failed[k],
                       approximateCalls=battle.approximations[k], decisions=battle.decisions[k])
    return dict(trainingEligible=False, calibrated=False, mapKey=battle.s.source["mapKey"],
                **battle.rule_info(), simulationSeed=battle.s.seed, reverse=battle.s.reverse,
                initial=battle._initial, fromTick=at, tick=w.tick, seconds=w.time,
                outcome=w.outcome, events=dict(w.counts), eventCountsByTick=interval.hexdigest(),
                eventsAfterTick=after, eventsChecked=checked, orderedEvents=event_log.hexdigest(),
                unassignedBlocks=blocks["unassigned"], checkedBlocks=suffix_blocks,
                checkedMovement={k: suffix_movement.row(k) for k in w.players},
                checksum=w.checksum(), state=freeze(battle).state, players=rows,
                resourceOrder=list(RESOURCES), replay=room.saved,
                points=room.points.ticks, parent=battle.run["parent"])
