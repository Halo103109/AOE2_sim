"""Read-only referee-side post-match accounting and reconciliation.

Summarizes economy, entity lifecycles (upgrades separated from deaths), HP
groups, actual vs overkill damage, building/siege impact, carrier losses,
idle/stuck forces, and team outcomes. Never mutates World or leaks player views.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from copy import copy
from math import floor, isfinite

from .dropoff import adjacent_berths
from .map import CARDINAL
from .reach import held_up
from .rules import RESOURCES
from .world import World

SCHEMA = "sim.accounting.v1"
CORE_TOTALS = frozenset(("spent", "refund", "collected", "delivered", "lost", "interrupted"))
OPTIONAL_TOTALS = ("trade_in", "trade_out", "objective_in")
KNOWN_TOTALS = CORE_TOTALS | frozenset(OPTIONAL_TOTALS)
ZERO_VEC = (0, 0, 0, 0)
_IDLE_TIME_REASON = (
    "engine has silent transitions to idle (e.g. build completion or vanished target) "
    "not logged in trace"
)
_BLOCKED_TIME_REASON = "blocked events log onset only; unblock ticks are not explicitly logged"
_DAMAGE_ERRS = frozenset(("invalid_damage_event", "unknown_damage_target"))
_ECON_ERRS = frozenset((
    "invalid_delivery", "invalid_trade_event", "invalid_objective_event",
    "invalid_refund", "invalid_repair_event",
))
_QUEUE_ERRS = frozenset((
    "queue_mismatch", "orphan_queue", "cancel_empty_queue", "invalid_cancel_index",
    "cancel_item_mismatch", "trained_empty_queue", "trained_item_mismatch",
    "interrupted_empty_queue", "researched_not_queued", "refund_cost_mismatch",
))
_ENTITY_ERRS = frozenset((
    "duplicate_spawn", "unknown_owner", "unspawned_trained", "unspawned_foundation",
    "trained_spawn_mismatch", "constructed_unknown_unit", "unknown_or_duplicate_death",
    "death_state_mismatch", "unknown_or_duplicate_removal", "removal_state_mismatch",
    "removed_without_death", "entity_state_mismatch",
    "alive_without_spawn", "alive_after_death", "produced_counter_mismatch",
    "constructed_counter_mismatch", "renewed_counter_mismatch", "losses_counter_mismatch",
    "techs_mismatch", "unit_unknown_owner",
))


def _num(value: int | float) -> int | float:
    if type(value) is int:
        return value
    val = float(value)
    if not isfinite(val):
        raise ValueError(f"non-finite numeric value: {value!r}")
    rounded = round(val, 6)
    if rounded == 0:
        return 0
    return int(rounded) if rounded.is_integer() else rounded


def _vec(values) -> tuple[int, int, int, int]:
    if values is None:
        return ZERO_VEC
    if len(values) != len(RESOURCES):
        raise ValueError(f"expected {len(RESOURCES)} resource values, got {values!r}")
    return tuple(int(v) for v in values)


def _add_vec(a, b) -> tuple[int, int, int, int]:
    return tuple(x + y for x, y in zip(a, b, strict=True))


def _sub_vec(a, b) -> tuple[int, int, int, int]:
    return tuple(x - y for x, y in zip(a, b, strict=True))


def _bundle(resource: str, amount: int) -> tuple[int, int, int, int]:
    return tuple(amount if r == resource else 0 for r in RESOURCES)


def _res_map(vec) -> dict[str, int]:
    return {"food": vec[0], "wood": vec[1], "gold": vec[2], "stone": vec[3], "total": sum(vec)}


def _side_key(slot) -> str:
    return f"team:{slot.team}" if slot.team is not None else f"solo:{slot.id}"


def _spec(world: World, owner: int | None, kind: str | None):
    if not kind:
        return None
    if owner in world.players and kind in world.players[owner].types:
        return world.players[owner].types[kind]
    return world.rules.types.get(kind)


def _initial_techs(world: World, slot) -> list[str]:
    faction = world.rules.civilizations.get(slot.civ)
    triggers = dict(faction.on_research) if faction else {}
    disabled = frozenset(faction.disabled) if faction else frozenset()
    initial = sorted(
        (t for t in world.rules.techs.values() if 0 < t.new_age <= slot.age),
        key=lambda t: (t.new_age, t.name),
    )
    techs = [
        t.name
        for t in initial
        if (t.upgrades or t.changes or t.effects or t.rates or t.supplies or t.name in triggers)
        and t.name not in disabled
    ]
    for name in slot.techs:
        tech = world.rules.techs.get(name)
        if tech is not None and not tech.new_age and name not in techs and name not in disabled:
            techs.append(name)
    return techs


def _err(errors: list[dict], code: str, scope: str, detail: str) -> None:
    errors.append({"code": code, "scope": scope, "detail": detail})


def _new_dmg() -> dict[str, int | float]:
    return {"hits": 0, "actual": 0.0, "overkill": 0.0}


def _add_dmg(bucket: dict, actual: float, overkill: float) -> None:
    bucket["hits"] += 1
    bucket["actual"] += actual
    bucket["overkill"] += overkill


def _merge_dmg(target: dict, src: dict) -> None:
    target["hits"] += src["hits"]
    target["actual"] += src["actual"]
    target["overkill"] += src["overkill"]


def _fin_dmg(bucket: dict) -> dict[str, int | float]:
    return {
        "hits": int(bucket["hits"]),
        "actual": _num(bucket["actual"]),
        "overkill": _num(bucket["overkill"]),
        "raw": _num(bucket["actual"] + bucket["overkill"]),
    }


def _fin_dmg_map(buckets: dict) -> dict[str, dict]:
    return {k: _fin_dmg(v) for k, v in sorted(buckets.items())}


def _fin_hp(bucket: dict, extra: dict | None = None) -> dict:
    row = {
        "count": bucket["count"],
        "hp": _num(bucket["hp"]),
        "max_hp": _num(bucket["max_hp"]),
        "value": _num(round(bucket["value"], 4)),
    }
    if extra:
        row.update(extra)
    return row


def _check_trace(world: World) -> dict:
    expected_counts = {k: v for k, v in world.counts.items() if v}
    recorded_counts = Counter(e.get("event") for e in world.events if isinstance(e, dict))
    expected_total = sum(expected_counts.values())
    recorded_total = len(world.events)
    diffs = {
        k: expected_counts.get(k, 0) - recorded_counts.get(k, 0)
        for k in sorted(expected_counts.keys() | recorded_counts.keys())
        if expected_counts.get(k, 0) != recorded_counts.get(k, 0)
    }
    if not world.trace:
        status, complete = "disabled", False
    elif recorded_total < expected_total:
        status, complete = "truncated", False
    elif diffs or recorded_total != expected_total:
        status, complete = "mismatch", False
    else:
        status, complete = "complete", True
    return {
        "enabled": bool(world.trace),
        "complete": complete,
        "status": status,
        "recorded_events": recorded_total,
        "expected_events": expected_total,
        "missing_events": diffs,
    }


def _damage_entries(event: dict):
    """Unpack standard single-target damage events or multi-hit splash payloads."""
    for key in ("hits", "targets"):
        seq = event.get(key)
        if isinstance(seq, list):
            for idx, item in enumerate(seq):
                if isinstance(item, dict):
                    yield (
                        item.get("target"),
                        item.get("damage", 0),
                        item.get("overkill", 0),
                        item.get("hp"),
                        item.get("splash", event.get("splash")),
                        idx > 0,
                    )
            return
    yield (
        event.get("target"),
        event.get("damage", 0),
        event.get("overkill", 0),
        event.get("hp"),
        event.get("splash"),
        False,
    )


def _new_player_trace() -> dict:
    return {
        "initial": Counter(), "trained": Counter(), "foundations": Counter(),
        "direct_spawn": Counter(), "constructed": Counter(), "renewed": Counter(),
        "upgraded_in": Counter(), "upgraded_out": Counter(), "deaths": Counter(),
        "removed": Counter(), "unaccounted_removed": Counter(), "upgrades": [],
        "ev_spent": ZERO_VEC, "ev_refund": ZERO_VEC,
        "ev_delivered": ZERO_VEC, "ev_interrupted": ZERO_VEC,
        "ev_trade_in": ZERO_VEC, "ev_trade_out": ZERO_VEC, "ev_objective_in": ZERO_VEC,
        "spent_cat": {c: ZERO_VEC for c in ("train", "research", "build", "renew", "repair")},
        "cancel_count": 0, "cancel_by_item": Counter(),
        "boarded": 0, "unloaded": 0,
        "carrier_lost": Counter(), "destroyed_carriers": [],
        "dealt_total": _new_dmg(), "dealt_enemy": _new_dmg(),
        "dealt_ff": _new_dmg(), "dealt_splash": _new_dmg(),
        "dealt_cat": {"units": _new_dmg(), "buildings": _new_dmg(), "unknown": _new_dmg()},
        "dealt_attacker": defaultdict(_new_dmg),
        "dealt_attacker_vkind": defaultdict(lambda: defaultdict(_new_dmg)),
        "dealt_attacker_vgroup": defaultdict(lambda: defaultdict(_new_dmg)),
        "dealt_vkind": defaultdict(_new_dmg), "dealt_vgroup": defaultdict(_new_dmg),
        "dealt_vplayer": defaultdict(_new_dmg),
        "taken_total": _new_dmg(), "taken_vkind": defaultdict(_new_dmg),
        "taken_vgroup": defaultdict(_new_dmg), "taken_akind": defaultdict(_new_dmg),
        "taken_aplayer": defaultdict(_new_dmg),
        "kills_total": 0, "kills_enemy": 0, "kills_friendly": 0,
        "kills_vkind": Counter(), "kills_vgroup": Counter(), "kills_reason": Counter(),
        "kills_kkind": Counter(), "kills_vplayer": Counter(),
        "deaths_total": 0, "deaths_friendly": 0, "deaths_reason": Counter(),
        "deaths_kind_reason": defaultdict(Counter), "deaths_kplayer": Counter(),
        "blocked_events": 0, "blocked_units": set(), "blocked_by_kind": Counter(),
        "sidestep_events": 0, "depleted_events": 0,
        "rejected_orders": 0, "rejected_by_reason": Counter(),
    }


def _replay_trace(world: World, errors: list[dict], unknowns: list[dict]) -> dict:
    events = world.events
    trained_targets, foundation_events = {}, {}
    for ev in events:
        if not isinstance(ev, dict):
            _err(errors, "invalid_event", "trace", f"non-dict event: {ev!r}")
            continue
        if ev.get("event") == "trained" and "target" in ev:
            trained_targets[ev["target"]] = ev
        elif ev.get("event") == "foundation" and "actor" in ev:
            foundation_events[ev["actor"]] = ev

    player_ids = sorted(world.players)
    pt = {pid: _new_player_trace() for pid in player_ids}
    researched = {pid: _initial_techs(world, world.players[pid].slot) for pid in player_ids}
    registry: dict[int, dict] = {}
    seen_trained, seen_foundations = set(), set()
    active_queues: dict[int, list[tuple[str, tuple[int, int, int, int]]]] = defaultdict(list)
    passenger_carrier: dict[int, int] = {}
    carrier_passengers: dict[int, set[int]] = defaultdict(set)
    destroyed_carriers: dict[int, dict] = {}
    fire_targets: dict[tuple[int, int], set[int]] = defaultdict(set)
    last_weapon: dict[tuple[int, int, int], str] = {}
    use_relations = world.systems is not None and world.systems.relations is not None
    active_pacts: set[tuple[int, int]] = set()
    saw_exchange = False
    saw_objectives = False
    unknown_dmg = _new_dmg()
    unknown_dmg_events = 0
    unknown_killer_deaths = 0

    def is_allied(a: int, b: int) -> bool:
        if a == b:
            return True
        if use_relations:
            if world.players[a].slot.side == world.players[b].slot.side:
                return True
            return ((a, b) if a < b else (b, a)) in active_pacts
        return world.allied(a, b)

    for ev in events:
        if not isinstance(ev, dict):
            continue
        etype, tick, actor = ev.get("event"), ev.get("tick", 0), ev.get("actor", 0)

        if etype == "spawn":
            owner, kind = ev.get("owner"), ev.get("kind_name")
            if owner not in pt:
                _err(errors, "unknown_owner", "spawn", f"spawn {actor} has unknown owner {owner}")
                continue
            if actor in registry:
                _err(errors, "duplicate_spawn", f"player:{owner}", f"duplicate spawn for unit {actor}")
                continue
            registry[actor] = {
                "owner": owner, "kind": kind, "spawn_kind": kind,
                "garrison": int(ev.get("garrison", 0)), "alive": True,
            }
            if actor in trained_targets:
                pt[owner]["trained"][kind] += 1
                seen_trained.add(actor)
            elif actor in foundation_events:
                pt[owner]["foundations"][kind] += 1
                seen_foundations.add(actor)
            elif tick == 0:
                pt[owner]["initial"][kind] += 1
            else:
                pt[owner]["direct_spawn"][kind] += 1

        elif etype == "queued":
            ent = registry.get(actor)
            if ent is None:
                _err(errors, "unknown_actor", "queued", f"queued on unknown unit {actor}")
                continue
            row, item, cvec = pt[ent["owner"]], ev.get("item", ""), _vec(ev.get("cost"))
            row["ev_spent"] = _add_vec(row["ev_spent"], cvec)
            cat = "research" if item in world.rules.techs else "train"
            row["spent_cat"][cat] = _add_vec(row["spent_cat"][cat], cvec)
            active_queues[actor].append((item, cvec))

        elif etype == "cancelled":
            ent = registry.get(actor)
            if ent is None:
                _err(errors, "unknown_actor", "cancelled", f"cancelled on unknown unit {actor}")
                continue
            owner, item, rvec = ent["owner"], ev.get("item", ""), _vec(ev.get("refund"))
            if any(v < 0 for v in rvec):
                _err(errors, "invalid_refund", f"player:{owner}", f"negative refund {rvec} on {actor}")
                continue
            row = pt[owner]
            row["ev_refund"] = _add_vec(row["ev_refund"], rvec)
            row["cancel_count"] += 1
            row["cancel_by_item"][item] += 1
            raw_idx = ev.get("index", 0)
            if type(raw_idx) is not int or raw_idx < 0:
                _err(errors, "invalid_cancel_index", f"player:{owner}", f"cancelled {item} on {actor} with invalid index {raw_idx!r}")
            elif not active_queues[actor]:
                _err(errors, "cancel_empty_queue", f"player:{owner}", f"cancelled {item} on {actor} with empty tracked queue")
            elif raw_idx >= len(active_queues[actor]):
                _err(errors, "invalid_cancel_index", f"player:{owner}", f"cancelled {item} on {actor} at index {raw_idx} >= queue length {len(active_queues[actor])}")
            else:
                q_item, paid = active_queues[actor].pop(raw_idx)
                if q_item != item:
                    _err(errors, "cancel_item_mismatch", f"player:{owner}", f"cancelled {item} on {actor} at index {raw_idx} != queued {q_item}")
                if paid != rvec:
                    _err(errors, "refund_cost_mismatch", f"player:{owner}", f"cancelled {item} on {actor} refunded {rvec} != paid {paid}")

        elif etype == "build_cancelled":
            owner, kind, rvec = ev.get("owner"), ev.get("kind_name", ""), _vec(ev.get("refund"))
            renewing = bool(ev.get("renewing"))
            ent = registry.get(actor)
            if ent is None or not ent["alive"]:
                _err(errors, "unknown_or_duplicate_removal", f"player:{owner}", f"build_cancelled for unknown or inactive unit {actor}")
                continue
            if owner not in pt or ent["owner"] != owner or ent["kind"] != kind:
                _err(errors, "removal_state_mismatch", f"player:{owner}", f"build_cancelled {actor} ({owner}, {kind}) != tracked ({ent['owner']}, {ent['kind']})")
                continue
            if any(v < 0 for v in rvec):
                _err(errors, "invalid_refund", f"player:{owner}", f"negative build refund {rvec} on {actor}")
                continue
            row = pt[owner]
            row["ev_refund"] = _add_vec(row["ev_refund"], rvec)
            row["cancel_count"] += 1
            row["cancel_by_item"][kind] += 1
            if not renewing:
                ent["alive"] = False
                row["removed"][kind] += 1

        elif etype == "removed":
            owner, kind = ev.get("owner"), ev.get("kind_name")
            ent = registry.get(actor)
            if ent is None or not ent["alive"]:
                _err(errors, "unknown_or_duplicate_removal", f"player:{owner}", f"removed for unknown or inactive unit {actor}")
                continue
            if owner not in pt or ent["owner"] != owner or ent["kind"] != kind:
                _err(errors, "removal_state_mismatch", f"player:{owner}", f"removed {actor} ({owner}, {kind}) != tracked ({ent['owner']}, {ent['kind']})")
                continue
            ent["alive"] = False
            pt[owner]["removed"][kind] += 1
            cid = passenger_carrier.pop(actor, None)
            if cid is not None:
                carrier_passengers[cid].discard(actor)
            carrier_passengers.pop(actor, None)

        elif etype == "trained":
            owner, target = ev.get("owner"), ev.get("target")
            if target in registry and (registry[target]["owner"] != owner or registry[target]["spawn_kind"] != ev.get("kind_name")):
                _err(errors, "trained_spawn_mismatch", f"player:{owner}", f"trained target {target} disagrees with spawn")
            if active_queues[actor]:
                q_item, _ = active_queues[actor].pop(0)
                if q_item != ev.get("kind_name"):
                    _err(errors, "trained_item_mismatch", f"player:{owner}", f"trained {ev.get('kind_name')} on {actor} != queued {q_item}")
            else:
                _err(errors, "trained_empty_queue", f"player:{owner}", f"trained on {actor} with empty tracked queue")

        elif etype == "foundation":
            ent = registry.get(actor)
            if ent is None:
                _err(errors, "unknown_actor", "foundation", f"foundation on unknown unit {actor}")
                continue
            row, cvec = pt[ent["owner"]], _vec(ev.get("cost"))
            row["ev_spent"] = _add_vec(row["ev_spent"], cvec)
            row["spent_cat"]["build"] = _add_vec(row["spent_cat"]["build"], cvec)

        elif etype == "constructed":
            ent, owner = registry.get(actor), ev.get("owner")
            if ent is None or not ent["alive"]:
                _err(errors, "constructed_unknown_unit", f"player:{owner}", f"constructed unknown or dead unit {actor}")
                continue
            pt[owner]["constructed"][ev.get("kind_name")] += 1

        elif etype == "reseeding":
            owner = ev.get("owner")
            if owner not in pt:
                _err(errors, "unknown_owner", "reseeding", f"reseeding unknown owner {owner}")
                continue
            cvec = _vec(ev.get("cost"))
            pt[owner]["ev_spent"] = _add_vec(pt[owner]["ev_spent"], cvec)
            pt[owner]["spent_cat"]["renew"] = _add_vec(pt[owner]["spent_cat"]["renew"], cvec)

        elif etype == "renewed":
            owner = ev.get("owner")
            if owner in pt:
                pt[owner]["renewed"][ev.get("kind_name")] += 1

        elif etype == "repair_paid":
            owner = ev.get("owner")
            worker = ev.get("worker")
            target = ev.get("target")
            raw_cost = ev.get("cost")
            scope = f"player:{owner}" if type(owner) is int and owner in pt else "repair"
            w_ent = registry.get(worker) if type(worker) is int else None
            t_ent = registry.get(target) if type(target) is int else None
            valid_cost = (
                isinstance(raw_cost, (list, tuple))
                and len(raw_cost) == len(RESOURCES)
                and all(type(v) is int and v >= 0 for v in raw_cost)
                and any(raw_cost)
            )
            if (
                type(owner) is not int
                or owner not in pt
                or type(actor) is not int
                or actor != worker
                or w_ent is None
                or not w_ent["alive"]
                or w_ent["owner"] != owner
                or t_ent is None
                or not t_ent["alive"]
                or target == worker
                or not is_allied(owner, t_ent["owner"])
                or not valid_cost
            ):
                _err(
                    errors,
                    "invalid_repair_event",
                    scope,
                    f"invalid repair_paid event at tick {tick}: owner={owner!r}, actor={actor!r}, worker={worker!r}, target={target!r}, cost={raw_cost!r}",
                )
                continue
            cvec = tuple(raw_cost)
            pt[owner]["ev_spent"] = _add_vec(pt[owner]["ev_spent"], cvec)
            pt[owner]["spent_cat"]["repair"] = _add_vec(pt[owner]["spent_cat"]["repair"], cvec)

        elif etype == "delivery":
            ent = registry.get(actor)
            if ent is None:
                _err(errors, "unknown_actor", "delivery", f"delivery by unknown unit {actor}")
                continue
            res, amt = ev.get("resource"), int(ev.get("amount", 0))
            if res not in RESOURCES or amt < 0:
                _err(errors, "invalid_delivery", f"player:{ent['owner']}", f"invalid delivery {res}={amt}")
                continue
            pt[ent["owner"]]["ev_delivered"] = _add_vec(pt[ent["owner"]]["ev_delivered"], _bundle(res, amt))

        elif etype == "researched":
            owner, item = ev.get("owner"), ev.get("item")
            if owner not in pt:
                _err(errors, "unknown_owner", "researched", f"researched unknown owner {owner}")
                continue
            popped = False
            for uid, q in active_queues.items():
                if q and registry.get(uid, {}).get("owner") == owner and q[0][0] == item:
                    q.pop(0)
                    popped = True
                    break
            if not popped:
                _err(errors, "researched_not_queued", f"player:{owner}", f"researched {item} without matching queued job")
            researched[owner].append(item)
            try:
                aliases = world.rules.profile(world.players[owner].slot.civ, researched[owner])[4]
            except ValueError as exc:
                _err(errors, "invalid_tech_profile", f"player:{owner}", str(exc))
                aliases = {}
            converted = Counter()
            for ent in registry.values():
                if ent["alive"] and ent["owner"] == owner:
                    new_kind = aliases.get(ent["kind"], ent["kind"])
                    if new_kind != ent["kind"]:
                        converted[(ent["kind"], new_kind)] += 1
                        ent["kind"] = new_kind
            for (old_k, new_k), cnt in sorted(converted.items()):
                pt[owner]["upgraded_out"][old_k] += cnt
                pt[owner]["upgraded_in"][new_k] += cnt
                pt[owner]["upgrades"].append({"tick": tick, "tech": item, "from": old_k, "to": new_k, "count": cnt})
            for uid, q in active_queues.items():
                if q and registry.get(uid, {}).get("owner") == owner:
                    for i, (q_item, q_cost) in enumerate(q):
                        if q_item not in world.rules.techs:
                            q[i] = (aliases.get(q_item, q_item), q_cost)

        elif etype in ("market_buy", "market_sell"):
            saw_exchange = True
            owner, item, amount, gold = ev.get("owner"), ev.get("item"), ev.get("amount"), ev.get("gold")
            ent = registry.get(actor)
            if (owner not in pt or ent is None or ent["owner"] != owner or item not in RESOURCES
                    or type(amount) is not int or amount < 0 or type(gold) is not int or gold < 0):
                _err(errors, "invalid_trade_event", f"player:{owner}", f"invalid {etype} event on {actor}")
                continue
            if etype == "market_buy":
                pt[owner]["ev_trade_out"] = _add_vec(pt[owner]["ev_trade_out"], _bundle("gold", gold))
                pt[owner]["ev_trade_in"] = _add_vec(pt[owner]["ev_trade_in"], _bundle(item, amount))
            else:
                pt[owner]["ev_trade_out"] = _add_vec(pt[owner]["ev_trade_out"], _bundle(item, amount))
                pt[owner]["ev_trade_in"] = _add_vec(pt[owner]["ev_trade_in"], _bundle("gold", gold))

        elif etype == "tribute":
            saw_exchange = True
            owner, recipient, item = ev.get("owner"), ev.get("recipient"), ev.get("item")
            amount, tax = ev.get("amount"), ev.get("tax")
            ent = registry.get(actor)
            if (owner not in pt or recipient not in pt or ent is None or ent["owner"] != owner
                    or item not in RESOURCES or type(amount) is not int or amount < 0
                    or type(tax) is not int or tax < 0 or tax > amount):
                _err(errors, "invalid_trade_event", f"player:{owner}", f"invalid tribute event on {actor}")
                continue
            pt[owner]["ev_trade_out"] = _add_vec(pt[owner]["ev_trade_out"], _bundle(item, amount))
            pt[recipient]["ev_trade_in"] = _add_vec(pt[recipient]["ev_trade_in"], _bundle(item, amount - tax))

        elif etype == "trade_delivered":
            saw_exchange = True
            owner, gold = ev.get("owner"), ev.get("gold")
            ent = registry.get(actor)
            if owner not in pt or ent is None or ent["owner"] != owner or type(gold) is not int or gold < 0:
                _err(errors, "invalid_trade_event", f"player:{owner}", f"invalid trade_delivered event on {actor}")
                continue
            pt[owner]["ev_trade_in"] = _add_vec(pt[owner]["ev_trade_in"], _bundle("gold", gold))

        elif etype == "objective_income":
            saw_objectives = True
            owner = ev.get("owner")
            try:
                amt = _vec(ev.get("amount"))
            except ValueError:
                amt = None
            if owner not in pt or amt is None or any(v < 0 for v in amt):
                _err(errors, "invalid_objective_event", f"player:{owner}", f"invalid objective_income event: {ev!r}")
                continue
            pt[owner]["ev_objective_in"] = _add_vec(pt[owner]["ev_objective_in"], amt)

        elif etype == "pact_began":
            a, b = ev.get("owner"), ev.get("peer")
            if a in pt and b in pt and a != b:
                active_pacts.add((a, b) if a < b else (b, a))

        elif etype == "pact_ended":
            a, b = ev.get("owner"), ev.get("peer")
            if a in pt and b in pt and a != b:
                active_pacts.discard((a, b) if a < b else (b, a))

        elif etype == "interrupted":
            ent = registry.get(actor)
            if ent is None:
                _err(errors, "unknown_actor", "interrupted", f"interrupted unknown unit {actor}")
                continue
            owner = ent["owner"]
            if active_queues[actor]:
                _, paid = active_queues[actor].pop(0)
                pt[owner]["ev_interrupted"] = _add_vec(pt[owner]["ev_interrupted"], paid)
            else:
                _err(errors, "interrupted_empty_queue", f"player:{owner}", f"interrupted {ev.get('item')} on {actor} with empty tracked queue")

        elif etype == "boarded":
            ent, carrier = registry.get(actor), ev.get("carrier")
            if ent is not None:
                pt[ent["owner"]]["boarded"] += 1
                passenger_carrier[actor] = carrier
                carrier_passengers[carrier].add(actor)

        elif etype == "unloaded":
            ent, carrier = registry.get(actor), ev.get("carrier")
            if ent is not None:
                pt[ent["owner"]]["unloaded"] += 1
            passenger_carrier.pop(actor, None)
            carrier_passengers.get(carrier, set()).discard(actor)

        elif etype == "fire":
            if ev.get("target") is not None:
                fire_targets[(ev.get("impact", tick), actor)].add(ev["target"])

        elif etype == "damage":
            a_ent = registry.get(actor)
            a_owner = a_ent["owner"] if a_ent is not None else None
            weapon = ev.get("weapon") or (a_ent["kind"] if a_ent is not None else "unknown")
            a_spec = _spec(world, a_owner, weapon)
            a_cat = ("buildings" if a_spec.footprint else "units") if a_spec is not None else "unknown"

            for target_id, raw_act, raw_ovk, rem_hp, explicit_splash, multi_sec in _damage_entries(ev):
                bad_num = (
                    type(raw_act) not in (int, float) or type(raw_ovk) not in (int, float)
                    or not isfinite(raw_act) or not isfinite(raw_ovk) or raw_act < 0 or raw_ovk < 0
                    or (rem_hp is not None and (type(rem_hp) not in (int, float) or not isfinite(rem_hp) or rem_hp < 0))
                )
                if bad_num:
                    _err(errors, "invalid_damage_event", "combat", f"invalid damage at tick {tick}: actor={actor}, target={target_id}")
                    continue
                v_ent = registry.get(target_id)
                if v_ent is None:
                    _err(errors, "unknown_damage_target", "combat", f"damage at tick {tick} to unspawned target {target_id}")
                    continue
                actual, overkill = float(raw_act), float(raw_ovk)
                v_owner, v_kind = v_ent["owner"], v_ent["kind"]
                v_spec = _spec(world, v_owner, v_kind)
                v_group = v_spec.group if v_spec is not None else "unknown"

                primaries = fire_targets.get((tick, actor))
                is_splash = bool(explicit_splash) if explicit_splash is not None else (
                    (target_id not in primaries) if primaries is not None else multi_sec
                )
                if a_owner is None:
                    _add_dmg(unknown_dmg, actual, overkill)
                    unknown_dmg_events += 1
                    aplayer_key = "unknown"
                else:
                    last_weapon[(tick, actor, target_id)] = weapon
                    aplayer_key = str(a_owner)
                    arow = pt[a_owner]
                    friendly = is_allied(a_owner, v_owner)
                    for bucket in (
                        arow["dealt_total"],
                        arow["dealt_ff" if friendly else "dealt_enemy"],
                        arow["dealt_cat"][a_cat],
                        arow["dealt_attacker"][weapon],
                        arow["dealt_attacker_vkind"][weapon][v_kind],
                        arow["dealt_attacker_vgroup"][weapon][v_group],
                        arow["dealt_vkind"][v_kind],
                        arow["dealt_vgroup"][v_group],
                        arow["dealt_vplayer"][str(v_owner)],
                    ):
                        _add_dmg(bucket, actual, overkill)
                    if is_splash:
                        _add_dmg(arow["dealt_splash"], actual, overkill)

                vrow = pt[v_owner]
                for bucket in (
                    vrow["taken_total"], vrow["taken_vkind"][v_kind], vrow["taken_vgroup"][v_group],
                    vrow["taken_akind"][weapon], vrow["taken_aplayer"][aplayer_key],
                ):
                    _add_dmg(bucket, actual, overkill)

        elif etype == "death":
            owner, kind, reason, source = ev.get("owner"), ev.get("kind_name"), ev.get("reason", "combat"), ev.get("source", 0)
            ent = registry.get(actor)
            if ent is None or not ent["alive"]:
                _err(errors, "unknown_or_duplicate_death", f"player:{owner}", f"death for unknown or already dead unit {actor}")
                continue
            if ent["owner"] != owner or ent["kind"] != kind:
                _err(errors, "death_state_mismatch", f"player:{owner}", f"death {actor} ({owner}, {kind}) != tracked ({ent['owner']}, {ent['kind']})")
            ent["alive"] = False
            vrow = pt[owner]
            vrow["deaths"][kind] += 1
            vrow["deaths_total"] += 1
            vrow["deaths_reason"][reason] += 1
            vrow["deaths_kind_reason"][kind][reason] += 1

            spec = _spec(world, owner, kind)
            if carrier_passengers.get(actor) or (spec is not None and spec.transport):
                entry = {"id": actor, "kind": kind, "tick": tick, "passengers_lost": 0, "passenger_kinds": Counter(), "source": source}
                destroyed_carriers[actor] = entry
                vrow["destroyed_carriers"].append(entry)

            cid = passenger_carrier.pop(actor, None)
            if cid is not None:
                carrier_passengers[cid].discard(actor)
            if reason == "carrier_lost":
                vrow["carrier_lost"][kind] += 1
                if cid in destroyed_carriers:
                    destroyed_carriers[cid]["passengers_lost"] += 1
                    destroyed_carriers[cid]["passenger_kinds"][kind] += 1

            k_ent = registry.get(source)
            if k_ent is None:
                unknown_killer_deaths += 1
                vrow["deaths_kplayer"]["unknown"] += 1
            else:
                k_owner = k_ent["owner"]
                k_kind = last_weapon.get((tick, source, actor), k_ent["kind"])
                friendly = is_allied(k_owner, owner)
                vrow["deaths_kplayer"][str(k_owner)] += 1
                krow = pt[k_owner]
                if friendly:
                    vrow["deaths_friendly"] += 1
                    krow["kills_friendly"] += 1
                else:
                    krow["kills_enemy"] += 1
                krow["kills_total"] += 1
                krow["kills_vkind"][kind] += 1
                krow["kills_vgroup"][spec.group if spec is not None else "unknown"] += 1
                krow["kills_reason"][reason] += 1
                krow["kills_kkind"][k_kind] += 1
                krow["kills_vplayer"][str(owner)] += 1

        elif etype == "blocked" and actor in registry:
            ent = registry[actor]
            pt[ent["owner"]]["blocked_events"] += 1
            pt[ent["owner"]]["blocked_units"].add(actor)
            pt[ent["owner"]]["blocked_by_kind"][ent["kind"]] += 1
        elif etype == "sidestep" and actor in registry:
            pt[registry[actor]["owner"]]["sidestep_events"] += 1
        elif etype == "depleted" and actor in registry:
            pt[registry[actor]["owner"]]["depleted_events"] += 1
        elif etype == "rejected" and ev.get("owner") in pt:
            pt[ev["owner"]]["rejected_orders"] += 1
            pt[ev["owner"]]["rejected_by_reason"][ev.get("reason", "unknown")] += 1

    # Cross-reference spawns, living units, counters, techs, and active queues.
    for uid in sorted(trained_targets.keys() - seen_trained):
        _err(errors, "unspawned_trained", "entities", f"trained target {uid} never spawned")
    for uid in sorted(foundation_events.keys() - seen_foundations):
        _err(errors, "unspawned_foundation", "entities", f"foundation {uid} never spawned")
    if unknown_dmg_events:
        unknowns.append({"kind": "damage_source", "count": unknown_dmg_events, "reason": "damage events referenced actor=0 or an unspawned source"})
    if unknown_killer_deaths:
        unknowns.append({"kind": "death_source", "count": unknown_killer_deaths, "reason": "death events referenced source=0 or an unspawned killer"})

    for uid, ent in registry.items():
        if not ent["alive"]:
            continue
        unit = world.units.get(uid)
        if unit is None:
            pt[ent["owner"]]["unaccounted_removed"][ent["kind"]] += 1
            _err(errors, "removed_without_death", f"player:{ent['owner']}", f"unit {uid} ({ent['kind']}) missing from world.units without death or removal event")
        elif unit.owner != ent["owner"] or unit.kind != ent["kind"]:
            _err(errors, "entity_state_mismatch", f"player:{unit.owner}", f"unit {uid} is ({unit.owner}, {unit.kind}) != tracked ({ent['owner']}, {ent['kind']})")
    for uid, unit in world.units.items():
        ent = registry.get(uid)
        if ent is None:
            _err(errors, "alive_without_spawn", f"player:{unit.owner}", f"living unit {uid} ({unit.kind}) has no spawn event")
        elif not ent["alive"]:
            _err(errors, "alive_after_death", f"player:{unit.owner}", f"unit {uid} ({unit.kind}) is alive after recorded death event")

    for label, world_ctr, pt_key, code in (
        ("produced", world.produced, "trained", "produced_counter_mismatch"),
        ("constructed", world.constructed, "constructed", "constructed_counter_mismatch"),
        ("renewed", world.renewed, "renewed", "renewed_counter_mismatch"),
        ("losses", world.losses, "deaths", "losses_counter_mismatch"),
    ):
        pairs = set(world_ctr) | {(pid, k) for pid in player_ids for k in pt[pid][pt_key]}
        for owner, kind in sorted(pairs):
            w_val = world_ctr.get((owner, kind), 0)
            e_val = pt[owner][pt_key].get(kind, 0) if owner in pt else 0
            if w_val != e_val:
                _err(errors, code, f"player:{owner}", f"world.{label}[{kind}]={w_val} != event count {e_val}")

    for pid in player_ids:
        if researched[pid] != list(world.players[pid].techs):
            _err(errors, "techs_mismatch", f"player:{pid}", f"player techs {list(world.players[pid].techs)} != replayed {researched[pid]}")
    for uid, unit in world.units.items():
        actual_jobs = [(job.item, _vec(job.spent)) for job in unit.queue]
        tracked_jobs = list(active_queues.get(uid, ()))
        if actual_jobs != tracked_jobs:
            _err(errors, "queue_mismatch", f"player:{unit.owner}", f"unit {uid} active queue {actual_jobs} != event-tracked {tracked_jobs}")
    for uid, tracked in active_queues.items():
        if tracked and uid not in world.units:
            owner = registry.get(uid, {}).get("owner")
            _err(errors, "orphan_queue", f"player:{owner}", f"dead unit {uid} still has {len(tracked)} un-interrupted tracked jobs")

    return {
        "players": pt,
        "registry": registry,
        "unknown_source_dmg": unknown_dmg,
        "saw_exchange": saw_exchange,
        "saw_objectives": saw_objectives,
    }


def _duration_note(world: World, reason: str) -> dict:
    if world.tick == 0:
        return {"status": "zero_duration", "ticks": 0, "seconds": 0, "reason": "match has not advanced past tick 0"}
    return {"status": "unknown", "ticks": None, "seconds": None, "reason": reason}


def _access_grid(world: World, pid: int):
    """Read-only physical passability grid for ``pid``, including current gate grants."""
    relations = world.systems.relations if world.systems is not None else None
    if relations is None or not relations.gates:
        return world.grid
    grants = {
        uid
        for uid, unit in world.units.items()
        if unit.kind in relations.gates and relations.passable(world, pid, unit)
    }
    if not grants:
        return world.grid
    layer = copy(world.grid)
    layer.walkable = world.grid.walkable | grants
    return layer


def _stranded_gatherers(world: World, pid: int, units: list, returning: list) -> list[int]:
    """Return IDs of returning gatherers with no physically reachable own completed depot."""
    if not returning:
        return []
    depots: dict[tuple[str, str], list[tuple]] = defaultdict(list)
    for u in units:
        if u.builders_needed or u.inside:
            continue
        spec = _spec(world, pid, u.kind)
        if spec is None or not spec.accepts:
            continue
        for res in spec.accepts:
            depots[(spec.medium, res)].append((u, spec))

    grid = None
    berths_by_depot: dict[int, set[tuple[int, int]]] = {}
    targets_by_key: dict[tuple[str, str], set[tuple[int, int]]] = {}
    comps_by_medium: dict[str, dict[tuple[int, int], int]] = {}
    next_cid: dict[str, int] = defaultdict(int)

    def component(medium: str, start: tuple[int, int]) -> int:
        comp = comps_by_medium.setdefault(medium, {})
        cid = comp.get(start)
        if cid is not None:
            return cid
        cid = next_cid[medium]
        next_cid[medium] = cid + 1
        comp[start] = cid
        queue = deque((start,))
        while queue:
            cx, cy = queue.popleft()
            for dx, dy in CARDINAL:
                nx, ny = cx + dx, cy + dy
                nxt = (nx, ny)
                if nxt not in comp and grid.open(nx, ny, medium):
                    comp[nxt] = cid
                    queue.append(nxt)
        return cid

    def targets_for(medium: str, cargo_kind: str) -> set[tuple[int, int]]:
        key = (medium, cargo_kind)
        cached = targets_by_key.get(key)
        if cached is not None:
            return cached
        cells: set[tuple[int, int]] = set()
        for depot, dspec in depots.get(key, ()):
            dcells = berths_by_depot.get(depot.id)
            if dcells is None:
                if dspec.footprint:
                    dcells = adjacent_berths(grid, depot, dspec, medium, include_footprint=True)
                else:
                    dx, dy = floor(depot.x), floor(depot.y)
                    if grid.open(dx, dy, medium):
                        dcells = {(dx, dy)}
                    else:
                        dcells = {
                            (dx + ox, dy + oy)
                            for ox, oy in CARDINAL
                            if grid.open(dx + ox, dy + oy, medium)
                        }
                berths_by_depot[depot.id] = dcells
            cells.update(dcells)
        targets_by_key[key] = cells
        return cells

    stranded: list[int] = []
    for u, spec in returning:
        key = (spec.medium, u.cargo_kind)
        if key not in depots:
            stranded.append(u.id)
            continue
        if grid is None:
            grid = _access_grid(world, pid)
        targets = targets_for(spec.medium, u.cargo_kind)
        if not targets:
            stranded.append(u.id)
            continue
        sx, sy = floor(u.x), floor(u.y)
        if grid.open(sx, sy, spec.medium):
            seeds = ((sx, sy),)
        else:
            seeds = tuple(
                (sx + dx, sy + dy)
                for dx, dy in CARDINAL
                if grid.open(sx + dx, sy + dy, spec.medium)
            )
        if not seeds:
            stranded.append(u.id)
            continue
        if any(cell in targets for cell in seeds):
            continue
        comp = comps_by_medium.setdefault(spec.medium, {})
        seed_cids = {component(spec.medium, cell) for cell in seeds}
        if not any(comp.get(cell) in seed_cids for cell in targets):
            stranded.append(u.id)
    return stranded


def _build_player(world: World, pid: int, units: list, inside_by_carrier: dict, replayed: dict | None,
                  winners_set: set[int], errors: list[dict], flags: dict[str, bool]) -> dict:
    p = world.players[pid]
    trace_ok = replayed is not None
    pt = replayed["players"][pid] if trace_ok else None
    scope = f"player:{pid}"

    # 1. Population, housing, carrier capacity, and living entity invariants.
    exp_pop = exp_housing = exp_reserved = 0
    queued_active = ZERO_VEC
    for u in units:
        spec = _spec(world, pid, u.kind)
        if spec is None:
            _err(errors, "unknown_unit_kind", scope, f"unknown kind {u.kind} on {u.id}")
            flags["entities"] = False
            continue
        exp_pop += spec.pop
        if not u.builders_needed:
            exp_housing += spec.housing
        for job in u.queue:
            exp_reserved += job.pop
            queued_active = _add_vec(queued_active, _vec(job.spent))
        if not isfinite(u.hp) or u.hp <= 0 or u.hp > spec.hp + 1e-5:
            _err(errors, "invalid_unit_hp", scope, f"unit {u.id} hp={u.hp} outside (0, {spec.hp}]")
            flags["entities"] = False
        if u.inside:
            host = world.units.get(u.inside)
            if host is None or host.owner != pid:
                _err(errors, "invalid_carrier", scope, f"unit {u.id} inside invalid carrier {u.inside}")
                flags["carriers"] = False
        if u.cargo < 0 or (u.cargo > 0 and u.cargo_kind not in RESOURCES):
            _err(errors, "invalid_cargo", scope, f"unit {u.id} invalid cargo {u.cargo_kind}={u.cargo}")
            flags["cargo"] = False
        n_pass = len(inside_by_carrier.get(u.id, ()))
        if trace_ok:
            garr = replayed["registry"].get(u.id, {}).get("garrison", 0)
            if u.capacity_used != garr + n_pass:
                _err(errors, "carrier_capacity_mismatch", scope, f"carrier {u.id} capacity_used={u.capacity_used} != garrison({garr})+passengers({n_pass})")
                flags["carriers"] = False
        elif u.capacity_used < n_pass:
            _err(errors, "carrier_capacity_mismatch", scope, f"carrier {u.id} capacity_used={u.capacity_used} < living passengers {n_pass}")
            flags["carriers"] = False

    for code, actual, expected in (
        ("population_mismatch", p.pop, exp_pop),
        ("reserved_population_mismatch", p.reserved, exp_reserved),
        ("housing_mismatch", p.housing, exp_housing),
    ):
        if actual != expected:
            _err(errors, code, scope, f"{code}: {actual} != {expected}")
            flags["population"] = False

    # 2. Economy & cargo reconciliation (with optional trade_in/trade_out/objective_in).
    unclassified = sorted(k for k in p.totals if k not in KNOWN_TOTALS)
    for key in unclassified:
        _err(errors, "unclassified_total_ledger", scope, f"unknown ledger key {key!r} in player.totals")
        flags["economy"] = False
    for key, vals in p.totals.items():
        if any(v < 0 for v in _vec(vals)):
            _err(errors, "negative_total", scope, f"negative value in totals[{key!r}]")
            flags["economy"] = False

    init_s, act_s = _vec(p.slot.stock), _vec(p.stock)
    spent, refund = _vec(p.totals.get("spent")), _vec(p.totals.get("refund"))
    collected, delivered = _vec(p.totals.get("collected")), _vec(p.totals.get("delivered"))
    cargo_lost, interrupted = _vec(p.totals.get("lost")), _vec(p.totals.get("interrupted"))
    trade_in, trade_out, obj_in = (_vec(p.totals.get(k)) for k in OPTIONAL_TOTALS)

    carrying_list = [0, 0, 0, 0]
    for u in units:
        if u.cargo and u.cargo_kind in RESOURCES:
            carrying_list[RESOURCES.index(u.cargo_kind)] += int(u.cargo)
    carrying = tuple(carrying_list)
    exp_s = tuple(init_s[i] + delivered[i] + refund[i] + trade_in[i] + obj_in[i] - spent[i] - trade_out[i] for i in range(4))
    stock_diff = _sub_vec(act_s, exp_s)
    cargo_diff = tuple(collected[i] - (delivered[i] + carrying[i] + cargo_lost[i]) for i in range(4))

    econ_balanced = not unclassified and not any(
        e["scope"] == scope and e["code"] in _ECON_ERRS for e in errors
    )
    if any(v < 0 for v in act_s):
        _err(errors, "negative_stock", scope, f"negative stock {act_s}")
        econ_balanced = flags["economy"] = False
    if stock_diff != ZERO_VEC:
        _err(errors, "stock_imbalance", scope, f"stock {act_s} != expected {exp_s}")
        econ_balanced = flags["economy"] = False
    if cargo_diff != ZERO_VEC:
        _err(errors, "cargo_imbalance", scope, f"collected {collected} != delivered+carrying+lost ({cargo_diff})")
        econ_balanced = flags["cargo"] = False

    if trace_ok:
        check_exchange = (world.systems is not None and world.systems.exchange is not None) or replayed["saw_exchange"]
        check_objectives = (world.systems is not None and world.systems.objectives is not None) or replayed["saw_objectives"]
        pairs = [
            ("spent", pt["ev_spent"], spent), ("refund", pt["ev_refund"], refund),
            ("delivered", pt["ev_delivered"], delivered), ("interrupted", pt["ev_interrupted"], interrupted),
        ]
        if check_exchange:
            pairs.extend((("trade_in", pt["ev_trade_in"], trade_in), ("trade_out", pt["ev_trade_out"], trade_out)))
        if check_objectives:
            pairs.append(("objective_in", pt["ev_objective_in"], obj_in))
        for name, ev_v, tot_v in pairs:
            if ev_v != tot_v:
                _err(errors, f"event_{name}_mismatch", scope, f"event {name} {ev_v} != player.totals[{name!r}] {tot_v}")
                econ_balanced = flags["economy"] = False
        spent_by_cat = {cat: _res_map(v) for cat, v in pt["spent_cat"].items()}
        cancellations = {"count": pt["cancel_count"], "refund": _res_map(pt["ev_refund"]), "by_item": dict(sorted(pt["cancel_by_item"].items()))}
        event_totals = {k: _res_map(pt[f"ev_{k}"]) for k, _, _ in pairs}
    else:
        spent_by_cat = cancellations = event_totals = None

    economy_out = {
        "initial_stock": _res_map(init_s), "stock": _res_map(act_s),
        "expected_stock": _res_map(exp_s), "stock_diff": _res_map(stock_diff),
        "collected": _res_map(collected), "delivered": _res_map(delivered),
        "carrying": _res_map(carrying), "cargo_lost": _res_map(cargo_lost), "cargo_diff": _res_map(cargo_diff),
        "spent": _res_map(spent), "refund": _res_map(refund), "net_spent": _res_map(_sub_vec(spent, refund)),
        "interrupted": _res_map(interrupted), "queued_active": _res_map(queued_active),
        "trade_in": _res_map(trade_in), "trade_out": _res_map(trade_out), "objective_in": _res_map(obj_in),
        "optional_ledgers": {k: k in p.totals for k in OPTIONAL_TOTALS},
        "spent_by_category": spent_by_cat, "cancellations": cancellations,
        "event_totals": event_totals, "balanced": econ_balanced,
    }
    if unclassified:
        economy_out["unclassified_totals"] = {k: _res_map(_vec(p.totals[k])) for k in unclassified}

    # 3. HP grouping and surviving counts.
    alive_by_kind = Counter(u.kind for u in units)
    alive_units = alive_buildings = alive_foundations = alive_renewing = 0
    hp_total = max_hp_total = hp_value_total = 0.0
    hp_cat = {c: {"count": 0, "hp": 0.0, "max_hp": 0.0, "value": 0.0} for c in ("units", "buildings")}
    hp_group = defaultdict(lambda: {"count": 0, "hp": 0.0, "max_hp": 0.0, "value": 0.0})
    hp_kind = defaultdict(lambda: {"count": 0, "hp": 0.0, "max_hp": 0.0, "value": 0.0, "foundations": 0})
    for u in units:
        spec = _spec(world, pid, u.kind)
        is_b = bool(spec.footprint) if spec is not None else False
        group = spec.group if spec is not None else "unknown"
        max_hp = spec.hp if spec is not None else u.hp
        val = (sum(spec.cost) * u.hp / spec.hp) if spec is not None else 0.0
        hp_total += u.hp
        max_hp_total += max_hp
        hp_value_total += val
        if is_b:
            alive_buildings += 1
            if u.builders_needed:
                if u.renewing:
                    alive_renewing += 1
                else:
                    alive_foundations += 1
                    hp_kind[u.kind]["foundations"] += 1
        else:
            alive_units += 1
        for bucket in (hp_cat["buildings" if is_b else "units"], hp_group[group], hp_kind[u.kind]):
            bucket["count"] += 1
            bucket["hp"] += u.hp
            bucket["max_hp"] += max_hp
            bucket["value"] += val

    hp_out = {
        "total": _num(hp_total), "max_total": _num(max_hp_total), "hp_value": _num(round(hp_value_total, 4)),
        "by_category": {k: _fin_hp(v) for k, v in hp_cat.items()},
        "by_group": {k: _fin_hp(v) for k, v in sorted(hp_group.items())},
        "by_kind": {
            k: _fin_hp(v, {
                "group": (_spec(world, pid, k).group if _spec(world, pid, k) else "unknown"),
                "is_building": bool(_spec(world, pid, k).footprint) if _spec(world, pid, k) else False,
                "foundations": v["foundations"],
            })
            for k, v in sorted(hp_kind.items())
        },
    }

    # 4. Entity lifecycle reconciliation.
    w_prod = {k: n for (o, k), n in world.produced.items() if o == pid and n}
    w_cons = {k: n for (o, k), n in world.constructed.items() if o == pid and n}
    w_ren = {k: n for (o, k), n in world.renewed.items() if o == pid and n}
    w_loss = {k: n for (o, k), n in world.losses.items() if o == pid and n}

    all_kinds = set(alive_by_kind) | set(w_prod) | set(w_cons) | set(w_ren) | set(w_loss)
    if trace_ok:
        for k in ("initial", "trained", "foundations", "direct_spawn", "constructed", "renewed", "upgraded_in", "upgraded_out", "deaths", "removed"):
            all_kinds |= set(pt[k])
    by_kind_ent, ent_balanced = {}, True
    for kind in sorted(all_kinds):
        spec = _spec(world, pid, kind)
        base = {"group": spec.group if spec is not None else "unknown", "is_building": bool(spec.footprint) if spec is not None else False}
        if trace_ok:
            vals = {k: pt[k][kind] for k in ("initial", "trained", "foundations", "direct_spawn", "constructed", "renewed", "upgraded_in", "upgraded_out", "deaths", "removed")}
            exp_al = (
                vals["initial"] + vals["trained"] + vals["foundations"] + vals["direct_spawn"]
                + vals["upgraded_in"] - vals["upgraded_out"] - vals["deaths"] - vals["removed"]
            )
            ok = (alive_by_kind[kind] == exp_al) and (pt["unaccounted_removed"][kind] == 0)
            if not ok:
                ent_balanced = flags["entities"] = False
            by_kind_ent[kind] = {**base, **vals, "alive": alive_by_kind[kind], "expected_alive": exp_al, "balanced": ok}
        else:
            by_kind_ent[kind] = {
                **base, "initial": None, "trained": w_prod.get(kind, 0), "foundations": None,
                "direct_spawn": None, "constructed": w_cons.get(kind, 0), "renewed": w_ren.get(kind, 0),
                "upgraded_in": None, "upgraded_out": None, "deaths": w_loss.get(kind, 0),
                "removed": None, "alive": alive_by_kind[kind], "expected_alive": None, "balanced": None,
            }

    entities_out = {
        "summary": {
            "initial": sum(pt["initial"].values()) if trace_ok else None,
            "trained": sum(pt["trained"].values()) if trace_ok else sum(w_prod.values()),
            "foundations": sum(pt["foundations"].values()) if trace_ok else None,
            "direct_spawn": sum(pt["direct_spawn"].values()) if trace_ok else None,
            "constructed": sum(pt["constructed"].values()) if trace_ok else sum(w_cons.values()),
            "renewed": sum(pt["renewed"].values()) if trace_ok else sum(w_ren.values()),
            "upgraded": sum(pt["upgraded_out"].values()) if trace_ok else None,
            "deaths": sum(pt["deaths"].values()) if trace_ok else sum(w_loss.values()),
            "removed": sum(pt["removed"].values()) if trace_ok else None,
            "alive": len(units), "alive_units": alive_units, "alive_buildings": alive_buildings,
            "alive_foundations": alive_foundations, "alive_renewing": alive_renewing,
            "balanced": ent_balanced if trace_ok else None,
        },
        "by_kind": by_kind_ent,
        "upgrades": pt["upgrades"] if trace_ok else None,
    }

    # 5. Combat damage, kills, deaths, and loss value.
    loss_vec = ZERO_VEC
    for kind, count in (pt["deaths"].items() if trace_ok else w_loss.items()):
        spec = _spec(world, pid, kind)
        if spec is not None:
            loss_vec = _add_vec(loss_vec, tuple(c * count for c in spec.cost))

    if trace_ok:
        by_attacker, buildings_dmg = {}, {}
        for akind, bucket in sorted(pt["dealt_attacker"].items()):
            aspec = _spec(world, pid, akind)
            is_b = bool(aspec.footprint) if aspec is not None else False
            vkind_map = _fin_dmg_map(pt["dealt_attacker_vkind"][akind])
            vgroup_map = _fin_dmg_map(pt["dealt_attacker_vgroup"][akind])
            by_attacker[akind] = {
                "group": aspec.group if aspec is not None else "unknown",
                "is_building": is_b, **_fin_dmg(bucket),
                "by_victim_kind": vkind_map, "by_victim_group": vgroup_map,
            }
            if is_b:
                buildings_dmg[akind] = {**_fin_dmg(bucket), "by_victim_kind": vkind_map, "by_victim_group": vgroup_map}
        cat_out = {k: _fin_dmg(pt["dealt_cat"][k]) for k in ("units", "buildings")}
        if pt["dealt_cat"]["unknown"]["hits"]:
            cat_out["unknown"] = _fin_dmg(pt["dealt_cat"]["unknown"])
        combat_out = {
            "damage_dealt": {
                "total": _fin_dmg(pt["dealt_total"]), "enemy": _fin_dmg(pt["dealt_enemy"]),
                "friendly_fire": _fin_dmg(pt["dealt_ff"]), "splash": _fin_dmg(pt["dealt_splash"]),
                "by_category": cat_out, "buildings": buildings_dmg, "by_attacker_kind": by_attacker,
                "by_victim_kind": _fin_dmg_map(pt["dealt_vkind"]),
                "by_victim_group": _fin_dmg_map(pt["dealt_vgroup"]),
                "by_victim_player": _fin_dmg_map(pt["dealt_vplayer"]),
            },
            "damage_taken": {
                "total": _fin_dmg(pt["taken_total"]),
                "by_victim_kind": _fin_dmg_map(pt["taken_vkind"]),
                "by_victim_group": _fin_dmg_map(pt["taken_vgroup"]),
                "by_attacker_kind": _fin_dmg_map(pt["taken_akind"]),
                "by_attacker_player": _fin_dmg_map(pt["taken_aplayer"]),
            },
            "kills": {
                "total": pt["kills_total"], "enemy": pt["kills_enemy"], "friendly": pt["kills_friendly"],
                "by_victim_kind": dict(sorted(pt["kills_vkind"].items())),
                "by_victim_group": dict(sorted(pt["kills_vgroup"].items())),
                "by_reason": dict(sorted(pt["kills_reason"].items())),
                "by_killer_kind": dict(sorted(pt["kills_kkind"].items())),
                "by_victim_player": dict(sorted(pt["kills_vplayer"].items())),
            },
            "deaths": {
                "total": pt["deaths_total"], "friendly": pt["deaths_friendly"],
                "by_kind": dict(sorted(pt["deaths"].items())),
                "by_reason": dict(sorted(pt["deaths_reason"].items())),
                "by_kind_and_reason": {k: dict(sorted(v.items())) for k, v in sorted(pt["deaths_kind_reason"].items())},
                "by_killer_player": dict(sorted(pt["deaths_kplayer"].items())),
                "loss_cost": _res_map(loss_vec), "loss_value": sum(loss_vec),
            },
        }
    else:
        combat_out = {
            "damage_dealt": None, "damage_taken": None, "kills": None,
            "deaths": {
                "total": sum(w_loss.values()), "friendly": None, "by_kind": dict(sorted(w_loss.items())),
                "by_reason": None, "by_kind_and_reason": None, "by_killer_player": None,
                "loss_cost": _res_map(loss_vec), "loss_value": sum(loss_vec),
            },
        }

    # 6. Carriers & transport summary.
    inside_now = [u for u in units if u.inside]
    carriers_out = {
        "boarded": pt["boarded"] if trace_ok else None,
        "unloaded": pt["unloaded"] if trace_ok else None,
        "currently_inside": len(inside_now),
        "currently_inside_by_kind": dict(sorted(Counter(u.kind for u in inside_now).items())),
        "carrier_lost_deaths": sum(pt["carrier_lost"].values()) if trace_ok else None,
        "carrier_lost_by_kind": dict(sorted(pt["carrier_lost"].items())) if trace_ok else None,
        "destroyed_carriers": [
            {**row, "passenger_kinds": dict(sorted(row["passenger_kinds"].items()))}
            for row in pt["destroyed_carriers"]
        ] if trace_ok else None,
    }

    # 7. Idle & stuck snapshot + event counts + explicit unknown durations.
    finish_targets = {u.order.target for u in units if not u.inside and u.order.verb == "finish"}
    end_idle, end_blocked, stalled, returning = [], [], [], []
    unreachable, no_depot = [], []
    end_idle_workers = end_idle_military = 0
    end_idle_kind, end_blocked_kind = Counter(), Counter()
    for u in units:
        spec = _spec(world, pid, u.kind)
        if spec is None:
            continue
        if spec.footprint:
            if u.builders_needed and not u.renewing and u.id not in finish_targets:
                stalled.append(u.id)
            continue
        if u.inside:
            continue
        if u.order.verb == "idle":
            end_idle.append(u.id)
            end_idle_kind[u.kind] += 1
            if spec.gathers:
                end_idle_workers += 1
            else:
                end_idle_military += 1
        if u.blocked > 0:
            end_blocked_kind[u.kind] += 1
            end_blocked.append({"id": u.id, "kind": u.kind, "verb": u.order.verb, "blocked_ticks": u.blocked, "blocked_s": _num(u.blocked / world.hz)})
        cause = held_up(world, u)
        if cause == "site":
            unreachable.append(u.id)
        elif cause == "no_depot":
            no_depot.append(u.id)
        if u.order.verb == "gather" and u.returning and u.cargo > 0:
            returning.append((u, spec))
    stranded = _stranded_gatherers(world, pid, units, returning)

    idle_stuck_out = {
        "end_idle_units": len(end_idle), "end_idle_workers": end_idle_workers, "end_idle_military": end_idle_military,
        "end_idle_by_kind": dict(sorted(end_idle_kind.items())), "end_idle_ids": sorted(end_idle),
        "end_blocked_units": len(end_blocked), "end_blocked_by_kind": dict(sorted(end_blocked_kind.items())),
        "end_blocked": sorted(end_blocked, key=lambda r: r["id"]),
        "end_stalled_foundations": len(stalled), "end_stalled_foundation_ids": sorted(stalled),
        "end_stranded_gatherers": len(stranded), "end_stranded_gatherer_ids": sorted(stranded),
        # On the way out, so never also stranded. Loads without any drop-off can be both.
        # Present only when there are any, so other summaries keep their bytes.
        **({"end_unreachable_gatherers": len(unreachable),
            "end_unreachable_gatherer_ids": sorted(unreachable)} if unreachable else {}),
        **({"end_loads_without_depot": len(no_depot),
            "end_load_without_depot_ids": sorted(no_depot)} if no_depot else {}),
        "blocked_events": pt["blocked_events"] if trace_ok else None,
        "blocked_units_ever": len(pt["blocked_units"]) if trace_ok else None,
        "blocked_events_by_kind": dict(sorted(pt["blocked_by_kind"].items())) if trace_ok else None,
        "sidestep_events": pt["sidestep_events"] if trace_ok else None,
        "depleted_events": pt["depleted_events"] if trace_ok else None,
        "rejected_orders": pt["rejected_orders"] if trace_ok else None,
        "rejected_by_reason": dict(sorted(pt["rejected_by_reason"].items())) if trace_ok else None,
        "idle_time": _duration_note(world, _IDLE_TIME_REASON),
        "blocked_time_total": _duration_note(world, _BLOCKED_TIME_REASON),
    }

    return {
        "id": pid, "team": p.slot.team, "side": _side_key(p.slot), "civ": p.slot.civ,
        "age": p.age, "era_s": {str(a): _num(t / world.hz) for a, t in sorted(world.ages.get(pid, {}).items())},
        "techs": list(p.techs), "defeated": bool(p.defeated), "winner": pid in winners_set,
        "population": {"current": p.pop, "reserved": p.reserved, "housing": p.housing, "limit": p.limit, "cap": p.slot.cap, "peak": world.peak_pop.get(pid, 0)},
        "economy": economy_out, "entities": entities_out, "hp": hp_out,
        "combat": combat_out, "carriers": carriers_out, "idle_and_stuck": idle_stuck_out,
    }


def _build_team(world: World, side_id: int, team_id: int | None, members: list[int],
                players_out: dict[str, dict], replayed: dict | None, winners_set: set[int]) -> dict:
    trace_ok = replayed is not None
    rows = [players_out[str(pid)] for pid in members]
    active = [pid for pid in members if not world.players[pid].defeated]
    defeated = [pid for pid in members if world.players[pid].defeated]

    def sum_res(section: str, field: str) -> dict[str, int]:
        acc = ZERO_VEC
        for r in rows:
            m = r[section][field] if section else r[field]
            acc = _add_vec(acc, (m["food"], m["wood"], m["gold"], m["stone"]))
        return _res_map(acc)

    hp_group = defaultdict(lambda: {"count": 0, "hp": 0.0, "max_hp": 0.0, "value": 0.0})
    hp_kind = defaultdict(lambda: {"count": 0, "hp": 0.0, "max_hp": 0.0, "value": 0.0, "foundations": 0})
    for r in rows:
        for g, v in r["hp"]["by_group"].items():
            for k in ("count", "hp", "max_hp", "value"):
                hp_group[g][k] += v[k]
        for kind, v in r["hp"]["by_kind"].items():
            for k in ("count", "hp", "max_hp", "value", "foundations"):
                hp_kind[kind][k] += v[k]

    loss_vec = ZERO_VEC
    for r in rows:
        lc = r["combat"]["deaths"]["loss_cost"]
        loss_vec = _add_vec(loss_vec, (lc["food"], lc["wood"], lc["gold"], lc["stone"]))

    if trace_ok:
        dealt = {k: _new_dmg() for k in ("total", "enemy", "ff", "splash")}
        cat = {k: _new_dmg() for k in ("units", "buildings", "unknown")}
        atk, atk_vk, atk_vg = defaultdict(_new_dmg), defaultdict(lambda: defaultdict(_new_dmg)), defaultdict(lambda: defaultdict(_new_dmg))
        bld, bld_vk, bld_vg = defaultdict(_new_dmg), defaultdict(lambda: defaultdict(_new_dmg)), defaultdict(lambda: defaultdict(_new_dmg))
        vk_d, vg_d = defaultdict(_new_dmg), defaultdict(_new_dmg)
        taken_t, vk_t, vg_t = _new_dmg(), defaultdict(_new_dmg), defaultdict(_new_dmg)
        k_reason, d_reason = Counter(), Counter()
        for pid in members:
            pt = replayed["players"][pid]
            for dst, src in ((dealt["total"], pt["dealt_total"]), (dealt["enemy"], pt["dealt_enemy"]),
                             (dealt["ff"], pt["dealt_ff"]), (dealt["splash"], pt["dealt_splash"]), (taken_t, pt["taken_total"])):
                _merge_dmg(dst, src)
            for k in cat:
                _merge_dmg(cat[k], pt["dealt_cat"][k])
            for akind, b in pt["dealt_attacker"].items():
                _merge_dmg(atk[akind], b)
                for k, v in pt["dealt_attacker_vkind"][akind].items():
                    _merge_dmg(atk_vk[akind][k], v)
                for k, v in pt["dealt_attacker_vgroup"][akind].items():
                    _merge_dmg(atk_vg[akind][k], v)
                aspec = _spec(world, pid, akind)
                if aspec is not None and aspec.footprint:
                    _merge_dmg(bld[akind], b)
                    for k, v in pt["dealt_attacker_vkind"][akind].items():
                        _merge_dmg(bld_vk[akind][k], v)
                    for k, v in pt["dealt_attacker_vgroup"][akind].items():
                        _merge_dmg(bld_vg[akind][k], v)
            for dst, src in ((vk_d, pt["dealt_vkind"]), (vg_d, pt["dealt_vgroup"]), (vk_t, pt["taken_vkind"]), (vg_t, pt["taken_vgroup"])):
                for k, v in src.items():
                    _merge_dmg(dst[k], v)
            k_reason.update(pt["kills_reason"])
            d_reason.update(pt["deaths_reason"])
        cat_out = {k: _fin_dmg(cat[k]) for k in ("units", "buildings")}
        if cat["unknown"]["hits"]:
            cat_out["unknown"] = _fin_dmg(cat["unknown"])
        team_combat = {
            "damage_dealt": {
                "total": _fin_dmg(dealt["total"]), "enemy": _fin_dmg(dealt["enemy"]),
                "friendly_fire": _fin_dmg(dealt["ff"]), "splash": _fin_dmg(dealt["splash"]),
                "by_category": cat_out,
                "buildings": {k: {**_fin_dmg(v), "by_victim_kind": _fin_dmg_map(bld_vk[k]), "by_victim_group": _fin_dmg_map(bld_vg[k])} for k, v in sorted(bld.items())},
                "by_attacker_kind": {k: {**_fin_dmg(v), "by_victim_kind": _fin_dmg_map(atk_vk[k]), "by_victim_group": _fin_dmg_map(atk_vg[k])} for k, v in sorted(atk.items())},
                "by_victim_kind": _fin_dmg_map(vk_d), "by_victim_group": _fin_dmg_map(vg_d),
            },
            "damage_taken": {"total": _fin_dmg(taken_t), "by_victim_kind": _fin_dmg_map(vk_t), "by_victim_group": _fin_dmg_map(vg_t)},
            "kills": {
                "total": sum(r["combat"]["kills"]["total"] for r in rows),
                "enemy": sum(r["combat"]["kills"]["enemy"] for r in rows),
                "friendly": sum(r["combat"]["kills"]["friendly"] for r in rows),
                "by_reason": dict(sorted(k_reason.items())),
            },
            "deaths": {
                "total": sum(r["combat"]["deaths"]["total"] for r in rows),
                "by_reason": dict(sorted(d_reason.items())),
                "loss_cost": _res_map(loss_vec), "loss_value": sum(loss_vec),
            },
        }
    else:
        team_combat = {
            "damage_dealt": None, "damage_taken": None, "kills": None,
            "deaths": {
                "total": sum(r["combat"]["deaths"]["total"] for r in rows),
                "by_reason": None, "loss_cost": _res_map(loss_vec), "loss_value": sum(loss_vec),
            },
        }

    trace_ent_keys = ("initial", "foundations", "direct_spawn", "upgraded", "removed")
    state_ent_keys = ("trained", "constructed", "renewed", "deaths", "alive", "alive_units", "alive_buildings")
    team_entities = {k: (sum(r["entities"]["summary"][k] for r in rows) if trace_ok else None) for k in trace_ent_keys}
    team_entities.update({k: sum(r["entities"]["summary"][k] for r in rows) for k in state_ent_keys})
    team_entities["balanced"] = all(r["entities"]["summary"]["balanced"] for r in rows) if trace_ok else None

    return {
        "side": side_id, "team": team_id, "players": members,
        "active_players": active, "defeated_players": defeated,
        "defeated": not active, "winner": any(pid in winners_set for pid in members),
        "population": {k: sum(r["population"][k] for r in rows) for k in ("current", "reserved", "housing", "limit", "cap")},
        "economy": {
            **{k: sum_res("economy", k) for k in ("initial_stock", "stock", "collected", "delivered", "carrying", "cargo_lost", "spent", "refund", "net_spent", "interrupted", "trade_in", "trade_out", "objective_in")},
            "balanced": all(r["economy"]["balanced"] for r in rows),
        },
        "entities": team_entities,
        "hp": {
            "total": _num(sum(r["hp"]["total"] for r in rows)),
            "max_total": _num(sum(r["hp"]["max_total"] for r in rows)),
            "hp_value": _num(round(sum(r["hp"]["hp_value"] for r in rows), 4)),
            "by_category": {
                c: {
                    "count": sum(r["hp"]["by_category"][c]["count"] for r in rows),
                    "hp": _num(sum(r["hp"]["by_category"][c]["hp"] for r in rows)),
                    "max_hp": _num(sum(r["hp"]["by_category"][c]["max_hp"] for r in rows)),
                    "value": _num(round(sum(r["hp"]["by_category"][c]["value"] for r in rows), 4)),
                }
                for c in ("units", "buildings")
            },
            "by_group": {k: _fin_hp(v) for k, v in sorted(hp_group.items())},
            "by_kind": {k: _fin_hp(v, {"foundations": v["foundations"]}) for k, v in sorted(hp_kind.items())},
        },
        "combat": team_combat,
        "idle_and_stuck": {
            **{k: sum(r["idle_and_stuck"][k] for r in rows) for k in ("end_idle_units", "end_idle_workers", "end_idle_military", "end_blocked_units", "end_stalled_foundations", "end_stranded_gatherers")},
            **{k: n for k in ("end_unreachable_gatherers", "end_loads_without_depot")
               if (n := sum(r["idle_and_stuck"].get(k, 0) for r in rows))},
            "blocked_events": sum(r["idle_and_stuck"]["blocked_events"] for r in rows) if trace_ok else None,
            "idle_time": _duration_note(world, _IDLE_TIME_REASON),
            "blocked_time_total": _duration_note(world, _BLOCKED_TIME_REASON),
        },
    }


def summarize(world: World, *, partial: bool = False) -> dict:
    """Return a JSON-serializable referee reconciliation report for ``world``.

    Raises ``ValueError`` when tracing is disabled or ``world.events`` is
    truncated/cleared (e.g. by ``sim.batch``), unless ``partial=True`` is
    passed. In partial mode, trace-dependent fields are ``None`` rather than ``0``.
    """
    if not isinstance(world, World):
        raise TypeError(f"expected a World instance, got {type(world).__name__}")

    trace_info = _check_trace(world)
    trace_ok = trace_info["complete"]
    if not trace_ok and not partial:
        raise ValueError(
            f"incomplete event trace ({trace_info['status']}): "
            f"recorded {trace_info['recorded_events']} of {trace_info['expected_events']} events; "
            "enable trace=True without clearing events or pass partial=True"
        )

    errors: list[dict] = []
    unknowns: list[dict] = []
    if world.tick > 0:
        unknowns.append({"kind": "idle_time", "reason": _IDLE_TIME_REASON})
        unknowns.append({"kind": "blocked_time_total", "reason": _BLOCKED_TIME_REASON})
    if not trace_ok:
        unknowns.append({"kind": "event_trace", "status": trace_info["status"], "reason": "trace-dependent metrics omitted as null rather than defaulted to 0"})

    replayed = _replay_trace(world, errors, unknowns) if trace_ok else None
    outcome = world.outcome or {"status": "running", "winners": []}
    winners = list(outcome["winners"])
    winners_set = set(winners)
    player_ids = sorted(world.players)

    own_units: dict[int, list] = {pid: [] for pid in player_ids}
    inside_by_carrier = defaultdict(list)
    for unit in world.units.values():
        if unit.owner in own_units:
            own_units[unit.owner].append(unit)
        else:
            _err(errors, "unit_unknown_owner", "entities", f"unit {unit.id} has unknown owner {unit.owner}")
        if unit.inside:
            inside_by_carrier[unit.inside].append(unit)

    flags = {k: True for k in ("economy", "cargo", "entities", "population", "carriers", "queues", "damage")}
    players_out = {
        str(pid): _build_player(world, pid, own_units[pid], inside_by_carrier, replayed, winners_set, errors, flags)
        for pid in player_ids
    }

    side_members: dict[str, list[int]] = defaultdict(list)
    side_meta: dict[str, tuple[tuple[int, int], int, int | None]] = {}
    for pid in player_ids:
        slot = world.players[pid].slot
        sk = _side_key(slot)
        side_members[sk].append(pid)
        side_meta[sk] = ((0, slot.team) if slot.team is not None else (1, slot.id), slot.side, slot.team)
    teams_out = {
        sk: _build_team(world, side_id, team_id, side_members[sk], players_out, replayed, winners_set)
        for sk, (_, side_id, team_id) in sorted(side_meta.items(), key=lambda kv: kv[1][0])
    }

    err_codes = {e["code"] for e in errors}
    if err_codes & _ECON_ERRS:
        flags["economy"] = False
    if err_codes & _DAMAGE_ERRS:
        flags["damage"] = False
    if err_codes & _QUEUE_ERRS:
        flags["queues"] = False
    if err_codes & _ENTITY_ERRS:
        flags["entities"] = False

    checks = {
        "trace": "ok" if trace_ok else trace_info["status"],
        "economy": "ok" if flags["economy"] else "error",
        "cargo": "ok" if flags["cargo"] else "error",
        "population": "ok" if flags["population"] else "error",
        "entities": ("ok" if flags["entities"] else "error") if trace_ok else "unavailable",
        "carriers": ("ok" if flags["carriers"] else "error") if trace_ok else ("partial" if flags["carriers"] else "error"),
        "queues": ("ok" if flags["queues"] else "error") if trace_ok else "unavailable",
        "damage": ("ok" if flags["damage"] else "error") if trace_ok else "unavailable",
    }

    return {
        "schema": SCHEMA,
        "match": {
            "tick": world.tick, "time": _num(world.time), "hz": world.hz, "seed": world.seed,
            "victory": world.victory, "status": outcome["status"], "winners": winners,
            "winning_sides": [sk for sk, row in teams_out.items() if row["winner"]],
            "defeated": [pid for pid in player_ids if world.players[pid].defeated],
            "surviving": [pid for pid in player_ids if not world.players[pid].defeated],
            "rules": {"label": world.rules.label, "fingerprint": world.rules.fingerprint},
        },
        "trace": trace_info,
        "reconciliation": {"ok": trace_ok and not errors, "state_ok": not errors, "checks": checks, "errors": errors},
        "unknowns": unknowns,
        "unknown_source_damage": _fin_dmg(replayed["unknown_source_dmg"]) if trace_ok else None,
        "players": players_out,
        "teams": teams_out,
    }
