"""Read-only referee-side post-match accounting and reconciliation.

Summarizes economy, entity lifecycles (including upgrades without treating
conversions as deaths), HP groups, actual vs overkill combat damage, building
and siege effectiveness, carrier losses, idle/stuck forces, and team outcomes.
Never mutates World and never exposes information to player controllers.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from math import isfinite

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


def _add_vec(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[int, int, int, int]:
    return tuple(x + y for x, y in zip(a, b, strict=True))


def _sub_vec(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[int, int, int, int]:
    return tuple(x - y for x, y in zip(a, b, strict=True))


def _bundle(resource: str, amount: int) -> tuple[int, int, int, int]:
    return tuple(amount if r == resource else 0 for r in RESOURCES)


def _res_map(vec: tuple[int, int, int, int]) -> dict[str, int]:
    return {
        "food": vec[0],
        "wood": vec[1],
        "gold": vec[2],
        "stone": vec[3],
        "total": sum(vec),
    }


def _side_key(slot) -> str:
    return f"team:{slot.team}" if slot.team is not None else f"solo:{slot.id}"


def _side_order(slot) -> tuple[int, int]:
    return (0, slot.team) if slot.team is not None else (1, slot.id)


def _spec(world: World, owner: int | None, kind: str | None):
    if not kind:
        return None
    if owner in world.players:
        spec = world.players[owner].types.get(kind)
        if spec is not None:
            return spec
    return world.rules.types.get(kind)


def _initial_techs(world: World, slot) -> list[str]:
    initial = sorted(
        (t for t in world.rules.techs.values() if 0 < t.new_age <= slot.age),
        key=lambda t: t.new_age,
    )
    techs = [
        t.name
        for t in initial
        if t.upgrades or t.changes or t.effects or t.rates or t.supplies
    ]
    techs.extend(slot.techs)
    return techs


def _new_dmg() -> dict[str, int | float]:
    return {"hits": 0, "actual": 0.0, "overkill": 0.0}


def _add_dmg(bucket: dict[str, int | float], actual: float, overkill: float) -> None:
    bucket["hits"] += 1
    bucket["actual"] += actual
    bucket["overkill"] += overkill


def _merge_dmg(target: dict[str, int | float], src: dict[str, int | float]) -> None:
    target["hits"] += src["hits"]
    target["actual"] += src["actual"]
    target["overkill"] += src["overkill"]


def _fin_dmg(bucket: dict[str, int | float]) -> dict[str, int | float]:
    actual = _num(bucket["actual"])
    overkill = _num(bucket["overkill"])
    return {
        "hits": int(bucket["hits"]),
        "actual": actual,
        "overkill": overkill,
        "raw": _num(bucket["actual"] + bucket["overkill"]),
    }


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
    hits = event.get("hits")
    if isinstance(hits, list):
        for idx, item in enumerate(hits):
            if isinstance(item, dict):
                explicit = item.get("splash", event.get("splash"))
                yield (
                    item.get("target"),
                    item.get("damage", 0),
                    item.get("overkill", 0),
                    item.get("hp"),
                    explicit,
                    idx > 0,
                )
        return
    targets = event.get("targets")
    if isinstance(targets, list):
        for idx, item in enumerate(targets):
            if isinstance(item, dict):
                explicit = item.get("splash", event.get("splash"))
                yield (
                    item.get("target"),
                    item.get("damage", 0),
                    item.get("overkill", 0),
                    item.get("hp"),
                    explicit,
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


def _replay_trace(world: World, errors: list[dict], unknowns: list[dict]) -> dict:
    events = world.events
    trained_targets: dict[int, dict] = {}
    foundation_events: dict[int, dict] = {}
    for ev in events:
        if not isinstance(ev, dict):
            errors.append({"code": "invalid_event", "scope": "trace", "detail": f"non-dict event: {ev!r}"})
            continue
        kind = ev.get("event")
        if kind == "trained" and "target" in ev:
            trained_targets[ev["target"]] = ev
        elif kind == "foundation" and "actor" in ev:
            foundation_events[ev["actor"]] = ev

    player_ids = sorted(world.players)
    researched_techs = {pid: _initial_techs(world, world.players[pid].slot) for pid in player_ids}
    player_aliases = {
        pid: world.rules.profile(world.players[pid].slot.civ, researched_techs[pid])[4]
        for pid in player_ids
    }

    # Persistent entity registry (retained after death for in-flight shots, kills, interrupts).
    registry: dict[int, dict] = {}
    seen_trained_targets: set[int] = set()
    seen_foundations: set[int] = set()

    # Entity lifecycle counts per player and kind.
    ent_initial = defaultdict(Counter)
    ent_trained = defaultdict(Counter)
    ent_foundations = defaultdict(Counter)
    ent_direct_spawn = defaultdict(Counter)
    ent_constructed = defaultdict(Counter)
    ent_renewed = defaultdict(Counter)
    ent_upgraded_in = defaultdict(Counter)
    ent_upgraded_out = defaultdict(Counter)
    ent_deaths = defaultdict(Counter)
    upgrades_log: dict[int, list[dict]] = {pid: [] for pid in player_ids}

    # Economy event accumulators.
    ev_spent = {pid: ZERO_VEC for pid in player_ids}
    ev_refund = {pid: ZERO_VEC for pid in player_ids}
    ev_delivered = {pid: ZERO_VEC for pid in player_ids}
    ev_interrupted = {pid: ZERO_VEC for pid in player_ids}
    spent_cat = {
        pid: {cat: ZERO_VEC for cat in ("train", "research", "build", "renew")}
        for pid in player_ids
    }
    cancel_count = Counter()
    cancel_by_item = defaultdict(Counter)
    # FIFO queue tracker per producer building uid -> list of (item, cost_vec)
    active_queues: dict[int, list[tuple[str, tuple[int, int, int, int]]]] = defaultdict(list)

    # Carrier / transport tracking.
    passenger_carrier: dict[int, int] = {}
    carrier_passengers: dict[int, set[int]] = defaultdict(set)
    boarded_counts = Counter()
    unloaded_counts = Counter()
    destroyed_carriers: dict[int, dict] = {}
    destroyed_carriers_by_owner: dict[int, list[dict]] = {pid: [] for pid in player_ids}
    carrier_lost_by_owner = defaultdict(Counter)

    # Combat tracking.
    fire_targets: dict[tuple[int, int], set[int]] = defaultdict(set)
    last_damage_weapon: dict[tuple[int, int, int], str] = {}
    unknown_source_dmg = _new_dmg()
    unknown_source_dmg_events = 0
    unknown_killer_deaths = 0

    dmg_dealt_total = {pid: _new_dmg() for pid in player_ids}
    dmg_dealt_enemy = {pid: _new_dmg() for pid in player_ids}
    dmg_dealt_ff = {pid: _new_dmg() for pid in player_ids}
    dmg_dealt_splash = {pid: _new_dmg() for pid in player_ids}
    dmg_dealt_cat = {pid: {"units": _new_dmg(), "buildings": _new_dmg(), "unknown": _new_dmg()} for pid in player_ids}
    dmg_dealt_attacker = {pid: defaultdict(_new_dmg) for pid in player_ids}
    dmg_dealt_attacker_vkind = {pid: defaultdict(lambda: defaultdict(_new_dmg)) for pid in player_ids}
    dmg_dealt_attacker_vgroup = {pid: defaultdict(lambda: defaultdict(_new_dmg)) for pid in player_ids}
    dmg_dealt_vkind = {pid: defaultdict(_new_dmg) for pid in player_ids}
    dmg_dealt_vgroup = {pid: defaultdict(_new_dmg) for pid in player_ids}
    dmg_dealt_vplayer = {pid: defaultdict(_new_dmg) for pid in player_ids}

    dmg_taken_total = {pid: _new_dmg() for pid in player_ids}
    dmg_taken_vkind = {pid: defaultdict(_new_dmg) for pid in player_ids}
    dmg_taken_vgroup = {pid: defaultdict(_new_dmg) for pid in player_ids}
    dmg_taken_akind = {pid: defaultdict(_new_dmg) for pid in player_ids}
    dmg_taken_aplayer = {pid: defaultdict(_new_dmg) for pid in player_ids}

    kills_total = Counter()
    kills_enemy = Counter()
    kills_friendly = Counter()
    kills_vkind = defaultdict(Counter)
    kills_vgroup = defaultdict(Counter)
    kills_reason = defaultdict(Counter)
    kills_kkind = defaultdict(Counter)
    kills_vplayer = defaultdict(Counter)

    deaths_total = Counter()
    deaths_friendly = Counter()
    deaths_reason = defaultdict(Counter)
    deaths_kind_reason = {pid: defaultdict(Counter) for pid in player_ids}
    deaths_kplayer = defaultdict(Counter)

    # Idle/stuck event signals.
    blocked_events = Counter()
    blocked_units_ever: dict[int, set[int]] = {pid: set() for pid in player_ids}
    blocked_by_kind = defaultdict(Counter)
    sidestep_events = Counter()
    depleted_events = Counter()
    rejected_orders = Counter()
    rejected_by_reason = defaultdict(Counter)

    for ev in events:
        if not isinstance(ev, dict):
            continue
        etype = ev.get("event")
        tick = ev.get("tick", 0)
        actor = ev.get("actor", 0)

        if etype == "spawn":
            owner = ev.get("owner")
            kind = ev.get("kind_name")
            if owner not in world.players:
                errors.append({"code": "unknown_owner", "scope": "spawn", "detail": f"spawn {actor} has unknown owner {owner}"})
                continue
            if actor in registry:
                errors.append({"code": "duplicate_spawn", "scope": f"player:{owner}", "detail": f"duplicate spawn for unit {actor}"})
                continue
            is_foundation = bool(ev.get("foundation", False))
            garrison = int(ev.get("garrison", 0))
            registry[actor] = {
                "owner": owner,
                "kind": kind,
                "spawn_kind": kind,
                "foundation": is_foundation,
                "garrison": garrison,
                "alive": True,
            }
            if actor in trained_targets:
                ent_trained[owner][kind] += 1
                seen_trained_targets.add(actor)
            elif actor in foundation_events:
                ent_foundations[owner][kind] += 1
                seen_foundations.add(actor)
            elif tick == 0:
                ent_initial[owner][kind] += 1
            else:
                ent_direct_spawn[owner][kind] += 1

        elif etype == "queued":
            ent = registry.get(actor)
            if ent is None:
                errors.append({"code": "unknown_actor", "scope": "queued", "detail": f"queued on unknown unit {actor}"})
                continue
            owner = ent["owner"]
            item = ev.get("item", "")
            cvec = _vec(ev.get("cost"))
            ev_spent[owner] = _add_vec(ev_spent[owner], cvec)
            cat = "research" if item in world.rules.techs else "train"
            spent_cat[owner][cat] = _add_vec(spent_cat[owner][cat], cvec)
            active_queues[actor].append((item, cvec))

        elif etype == "cancelled":
            ent = registry.get(actor)
            if ent is None:
                errors.append({"code": "unknown_actor", "scope": "cancelled", "detail": f"cancelled on unknown unit {actor}"})
                continue
            owner = ent["owner"]
            item = ev.get("item", "")
            rvec = _vec(ev.get("refund"))
            ev_refund[owner] = _add_vec(ev_refund[owner], rvec)
            cancel_count[owner] += 1
            cancel_by_item[owner][item] += 1
            if active_queues[actor]:
                _, paid = active_queues[actor].pop(0)
                if paid != rvec:
                    errors.append({
                        "code": "refund_cost_mismatch",
                        "scope": f"player:{owner}",
                        "detail": f"cancelled {item} on {actor} refunded {rvec} != paid {paid}",
                    })
            else:
                errors.append({
                    "code": "cancel_empty_queue",
                    "scope": f"player:{owner}",
                    "detail": f"cancelled {item} on {actor} with empty tracked queue",
                })

        elif etype == "trained":
            owner = ev.get("owner")
            target = ev.get("target")
            if target in registry:
                t_ent = registry[target]
                if t_ent["owner"] != owner or t_ent["spawn_kind"] != ev.get("kind_name"):
                    errors.append({
                        "code": "trained_spawn_mismatch",
                        "scope": f"player:{owner}",
                        "detail": f"trained target {target} ({owner}, {ev.get('kind_name')}) != spawn ({t_ent['owner']}, {t_ent['spawn_kind']})",
                    })
            if active_queues[actor]:
                active_queues[actor].pop(0)
            else:
                errors.append({
                    "code": "trained_empty_queue",
                    "scope": f"player:{owner}",
                    "detail": f"trained on {actor} with empty tracked queue",
                })

        elif etype == "foundation":
            ent = registry.get(actor)
            if ent is None:
                errors.append({"code": "unknown_actor", "scope": "foundation", "detail": f"foundation on unknown unit {actor}"})
                continue
            owner = ent["owner"]
            cvec = _vec(ev.get("cost"))
            ev_spent[owner] = _add_vec(ev_spent[owner], cvec)
            spent_cat[owner]["build"] = _add_vec(spent_cat[owner]["build"], cvec)

        elif etype == "constructed":
            ent = registry.get(actor)
            owner = ev.get("owner")
            kind = ev.get("kind_name")
            if ent is None or not ent["alive"]:
                errors.append({"code": "constructed_unknown_unit", "scope": f"player:{owner}", "detail": f"constructed unknown or dead unit {actor}"})
                continue
            ent["foundation"] = False
            ent_constructed[owner][kind] += 1

        elif etype == "reseeding":
            owner = ev.get("owner")
            if owner not in world.players:
                errors.append({"code": "unknown_owner", "scope": "reseeding", "detail": f"reseeding unknown owner {owner}"})
                continue
            cvec = _vec(ev.get("cost"))
            ev_spent[owner] = _add_vec(ev_spent[owner], cvec)
            spent_cat[owner]["renew"] = _add_vec(spent_cat[owner]["renew"], cvec)

        elif etype == "renewed":
            owner = ev.get("owner")
            kind = ev.get("kind_name")
            if owner in world.players:
                ent_renewed[owner][kind] += 1

        elif etype == "delivery":
            ent = registry.get(actor)
            if ent is None:
                errors.append({"code": "unknown_actor", "scope": "delivery", "detail": f"delivery by unknown unit {actor}"})
                continue
            owner = ent["owner"]
            res = ev.get("resource")
            amt = int(ev.get("amount", 0))
            if res not in RESOURCES or amt < 0:
                errors.append({"code": "invalid_delivery", "scope": f"player:{owner}", "detail": f"invalid delivery {res}={amt}"})
                continue
            ev_delivered[owner] = _add_vec(ev_delivered[owner], _bundle(res, amt))

        elif etype == "researched":
            owner = ev.get("owner")
            item = ev.get("item")
            if owner not in world.players:
                errors.append({"code": "unknown_owner", "scope": "researched", "detail": f"researched unknown owner {owner}"})
                continue
            # Pop the matching queued research job from the owner's producer building.
            popped = False
            for uid, q in active_queues.items():
                if q and registry.get(uid, {}).get("owner") == owner and q[0][0] == item:
                    q.pop(0)
                    popped = True
                    break
            if not popped:
                errors.append({
                    "code": "researched_not_queued",
                    "scope": f"player:{owner}",
                    "detail": f"researched {item} without matching queued job",
                })
            researched_techs[owner].append(item)
            try:
                aliases = world.rules.profile(world.players[owner].slot.civ, researched_techs[owner])[4]
            except ValueError as exc:
                errors.append({"code": "invalid_tech_profile", "scope": f"player:{owner}", "detail": str(exc)})
                aliases = player_aliases[owner]
            player_aliases[owner] = aliases
            converted_pairs = Counter()
            for ent in registry.values():
                if ent["alive"] and ent["owner"] == owner:
                    old_kind = ent["kind"]
                    new_kind = aliases.get(old_kind, old_kind)
                    if new_kind != old_kind:
                        ent["kind"] = new_kind
                        converted_pairs[(old_kind, new_kind)] += 1
            for (old_kind, new_kind), cnt in sorted(converted_pairs.items()):
                ent_upgraded_out[owner][old_kind] += cnt
                ent_upgraded_in[owner][new_kind] += cnt
                upgrades_log[owner].append({
                    "tick": tick,
                    "tech": item,
                    "from": old_kind,
                    "to": new_kind,
                    "count": cnt,
                })

        elif etype == "interrupted":
            ent = registry.get(actor)
            if ent is None:
                errors.append({"code": "unknown_actor", "scope": "interrupted", "detail": f"interrupted unknown unit {actor}"})
                continue
            owner = ent["owner"]
            if active_queues[actor]:
                _, paid = active_queues[actor].pop(0)
                ev_interrupted[owner] = _add_vec(ev_interrupted[owner], paid)
            else:
                errors.append({
                    "code": "interrupted_empty_queue",
                    "scope": f"player:{owner}",
                    "detail": f"interrupted {ev.get('item')} on {actor} with empty tracked queue",
                })

        elif etype == "boarded":
            ent = registry.get(actor)
            carrier = ev.get("carrier")
            if ent is not None:
                boarded_counts[ent["owner"]] += 1
                passenger_carrier[actor] = carrier
                carrier_passengers[carrier].add(actor)

        elif etype == "unloaded":
            ent = registry.get(actor)
            carrier = ev.get("carrier")
            if ent is not None:
                unloaded_counts[ent["owner"]] += 1
            passenger_carrier.pop(actor, None)
            if carrier in carrier_passengers:
                carrier_passengers[carrier].discard(actor)

        elif etype == "fire":
            impact = ev.get("impact", tick)
            target = ev.get("target")
            if target is not None:
                fire_targets[(impact, actor)].add(target)

        elif etype == "damage":
            attacker_ent = registry.get(actor)
            attacker_owner = attacker_ent["owner"] if attacker_ent is not None else None
            weapon = ev.get("weapon") or (attacker_ent["kind"] if attacker_ent is not None else "unknown")
            attacker_spec = _spec(world, attacker_owner, weapon)
            if attacker_spec is not None:
                attacker_cat = "buildings" if attacker_spec.footprint else "units"
            else:
                attacker_cat = "unknown"

            for target_id, raw_actual, raw_overkill, rem_hp, explicit_splash, multi_secondary in _damage_entries(ev):
                if (
                    type(raw_actual) not in (int, float)
                    or type(raw_overkill) not in (int, float)
                    or not isfinite(raw_actual)
                    or not isfinite(raw_overkill)
                    or raw_actual < 0
                    or raw_overkill < 0
                    or (rem_hp is not None and (type(rem_hp) not in (int, float) or not isfinite(rem_hp) or rem_hp < 0))
                ):
                    errors.append({
                        "code": "invalid_damage_event",
                        "scope": "combat",
                        "detail": f"invalid damage values at tick {tick}: actor={actor}, target={target_id}",
                    })
                    continue

                actual = float(raw_actual)
                overkill = float(raw_overkill)
                victim_ent = registry.get(target_id)
                if victim_ent is None:
                    errors.append({
                        "code": "unknown_damage_target",
                        "scope": "combat",
                        "detail": f"damage at tick {tick} to unspawned target {target_id}",
                    })
                    continue
                victim_owner = victim_ent["owner"]
                victim_kind = victim_ent["kind"]
                victim_spec = _spec(world, victim_owner, victim_kind)
                victim_group = victim_spec.group if victim_spec is not None else "unknown"

                if explicit_splash is not None:
                    is_splash = bool(explicit_splash)
                else:
                    primaries = fire_targets.get((tick, actor))
                    is_splash = (target_id not in primaries) if primaries is not None else multi_secondary

                if attacker_owner is None:
                    _add_dmg(unknown_source_dmg, actual, overkill)
                    unknown_source_dmg_events += 1
                    aplayer_key = "unknown"
                else:
                    last_damage_weapon[(tick, actor, target_id)] = weapon
                    aplayer_key = str(attacker_owner)
                    friendly = attacker_owner == victim_owner or world.allied(attacker_owner, victim_owner)
                    _add_dmg(dmg_dealt_total[attacker_owner], actual, overkill)
                    _add_dmg(dmg_dealt_ff[attacker_owner] if friendly else dmg_dealt_enemy[attacker_owner], actual, overkill)
                    if is_splash:
                        _add_dmg(dmg_dealt_splash[attacker_owner], actual, overkill)
                    _add_dmg(dmg_dealt_cat[attacker_owner][attacker_cat], actual, overkill)
                    _add_dmg(dmg_dealt_attacker[attacker_owner][weapon], actual, overkill)
                    _add_dmg(dmg_dealt_attacker_vkind[attacker_owner][weapon][victim_kind], actual, overkill)
                    _add_dmg(dmg_dealt_attacker_vgroup[attacker_owner][weapon][victim_group], actual, overkill)
                    _add_dmg(dmg_dealt_vkind[attacker_owner][victim_kind], actual, overkill)
                    _add_dmg(dmg_dealt_vgroup[attacker_owner][victim_group], actual, overkill)
                    _add_dmg(dmg_dealt_vplayer[attacker_owner][str(victim_owner)], actual, overkill)

                _add_dmg(dmg_taken_total[victim_owner], actual, overkill)
                _add_dmg(dmg_taken_vkind[victim_owner][victim_kind], actual, overkill)
                _add_dmg(dmg_taken_vgroup[victim_owner][victim_group], actual, overkill)
                _add_dmg(dmg_taken_akind[victim_owner][weapon], actual, overkill)
                _add_dmg(dmg_taken_aplayer[victim_owner][aplayer_key], actual, overkill)

        elif etype == "death":
            owner = ev.get("owner")
            kind = ev.get("kind_name")
            reason = ev.get("reason", "combat")
            source = ev.get("source", 0)
            ent = registry.get(actor)
            if ent is None or not ent["alive"]:
                errors.append({
                    "code": "unknown_or_duplicate_death",
                    "scope": f"player:{owner}",
                    "detail": f"death for unknown or already dead unit {actor}",
                })
                continue
            if ent["owner"] != owner or ent["kind"] != kind:
                errors.append({
                    "code": "death_state_mismatch",
                    "scope": f"player:{owner}",
                    "detail": f"death {actor} reported ({owner}, {kind}) != tracked ({ent['owner']}, {ent['kind']})",
                })
            ent["alive"] = False
            ent_deaths[owner][kind] += 1
            deaths_total[owner] += 1
            deaths_reason[owner][reason] += 1
            deaths_kind_reason[owner][kind][reason] += 1

            # Record carrier destruction so subsequent carrier_lost deaths attach cleanly.
            spec = _spec(world, owner, kind)
            if carrier_passengers.get(actor) or (spec is not None and spec.transport):
                entry = {
                    "id": actor,
                    "kind": kind,
                    "tick": tick,
                    "passengers_lost": 0,
                    "passenger_kinds": Counter(),
                    "source": source,
                }
                destroyed_carriers[actor] = entry
                destroyed_carriers_by_owner[owner].append(entry)

            if reason == "carrier_lost":
                carrier_lost_by_owner[owner][kind] += 1
                carrier_id = passenger_carrier.pop(actor, None)
                if carrier_id is not None:
                    carrier_passengers[carrier_id].discard(actor)
                    if carrier_id in destroyed_carriers:
                        destroyed_carriers[carrier_id]["passengers_lost"] += 1
                        destroyed_carriers[carrier_id]["passenger_kinds"][kind] += 1
            else:
                carrier_id = passenger_carrier.pop(actor, None)
                if carrier_id is not None:
                    carrier_passengers[carrier_id].discard(actor)

            killer_ent = registry.get(source)
            if killer_ent is None:
                unknown_killer_deaths += 1
                deaths_kplayer[owner]["unknown"] += 1
            else:
                k_owner = killer_ent["owner"]
                k_kind = last_damage_weapon.get((tick, source, actor), killer_ent["kind"])
                friendly = k_owner == owner or world.allied(k_owner, owner)
                deaths_kplayer[owner][str(k_owner)] += 1
                if friendly:
                    deaths_friendly[owner] += 1
                    kills_friendly[k_owner] += 1
                else:
                    kills_enemy[k_owner] += 1
                kills_total[k_owner] += 1
                kills_vkind[k_owner][kind] += 1
                v_spec = _spec(world, owner, kind)
                kills_vgroup[k_owner][v_spec.group if v_spec is not None else "unknown"] += 1
                kills_reason[k_owner][reason] += 1
                kills_kkind[k_owner][k_kind] += 1
                kills_vplayer[k_owner][str(owner)] += 1

        elif etype == "blocked":
            ent = registry.get(actor)
            if ent is not None:
                owner = ent["owner"]
                blocked_events[owner] += 1
                blocked_units_ever[owner].add(actor)
                blocked_by_kind[owner][ent["kind"]] += 1

        elif etype == "sidestep":
            ent = registry.get(actor)
            if ent is not None:
                sidestep_events[ent["owner"]] += 1

        elif etype == "depleted":
            ent = registry.get(actor)
            if ent is not None:
                depleted_events[ent["owner"]] += 1

        elif etype == "rejected":
            owner = ev.get("owner")
            if owner in world.players:
                rejected_orders[owner] += 1
                rejected_by_reason[owner][ev.get("reason", "unknown")] += 1

    # Verify trained/foundation cross-references.
    for uid in sorted(trained_targets.keys() - seen_trained_targets):
        errors.append({"code": "unspawned_trained", "scope": "entities", "detail": f"trained target {uid} never spawned"})
    for uid in sorted(foundation_events.keys() - seen_foundations):
        errors.append({"code": "unspawned_foundation", "scope": "entities", "detail": f"foundation {uid} never spawned"})

    if unknown_source_dmg_events:
        unknowns.append({
            "kind": "damage_source",
            "count": unknown_source_dmg_events,
            "reason": "damage events referenced actor=0 or an unspawned source",
        })
    if unknown_killer_deaths:
        unknowns.append({
            "kind": "death_source",
            "count": unknown_killer_deaths,
            "reason": "death events referenced source=0 or an unspawned killer",
        })

    # Reconcile tracked live entities against world.units.
    removed_by_owner = defaultdict(Counter)
    for uid, ent in registry.items():
        if not ent["alive"]:
            continue
        unit = world.units.get(uid)
        if unit is None:
            removed_by_owner[ent["owner"]][ent["kind"]] += 1
            errors.append({
                "code": "removed_without_death",
                "scope": f"player:{ent['owner']}",
                "detail": f"unit {uid} ({ent['kind']}) missing from world.units without death event",
            })
        elif unit.owner != ent["owner"] or unit.kind != ent["kind"]:
            errors.append({
                "code": "entity_state_mismatch",
                "scope": f"player:{unit.owner}",
                "detail": f"unit {uid} is ({unit.owner}, {unit.kind}) != tracked ({ent['owner']}, {ent['kind']})",
            })

    for uid, unit in world.units.items():
        ent = registry.get(uid)
        if ent is None:
            errors.append({
                "code": "alive_without_spawn",
                "scope": f"player:{unit.owner}",
                "detail": f"living unit {uid} ({unit.kind}) has no spawn event",
            })
        elif not ent["alive"]:
            errors.append({
                "code": "alive_after_death",
                "scope": f"player:{unit.owner}",
                "detail": f"unit {uid} ({unit.kind}) is alive after recorded death event",
            })

    # Cross-check world counters against replayed events.
    for (owner, kind), count in sorted(world.produced.items()):
        if ent_trained[owner][kind] != count:
            errors.append({
                "code": "produced_counter_mismatch",
                "scope": f"player:{owner}",
                "detail": f"produced[{kind}]={count} != trained events {ent_trained[owner][kind]}",
            })
    for owner in player_ids:
        for kind, count in sorted(ent_trained[owner].items()):
            if world.produced.get((owner, kind), 0) != count:
                errors.append({
                    "code": "produced_counter_mismatch",
                    "scope": f"player:{owner}",
                    "detail": f"trained events[{kind}]={count} != world.produced {world.produced.get((owner, kind), 0)}",
                })
    for (owner, kind), count in sorted(world.constructed.items()):
        if ent_constructed[owner][kind] != count:
            errors.append({
                "code": "constructed_counter_mismatch",
                "scope": f"player:{owner}",
                "detail": f"constructed[{kind}]={count} != constructed events {ent_constructed[owner][kind]}",
            })
    for owner in player_ids:
        for kind, count in sorted(ent_constructed[owner].items()):
            if world.constructed.get((owner, kind), 0) != count:
                errors.append({
                    "code": "constructed_counter_mismatch",
                    "scope": f"player:{owner}",
                    "detail": f"constructed events[{kind}]={count} != world.constructed {world.constructed.get((owner, kind), 0)}",
                })
    for (owner, kind), count in sorted(world.renewed.items()):
        if ent_renewed[owner][kind] != count:
            errors.append({
                "code": "renewed_counter_mismatch",
                "scope": f"player:{owner}",
                "detail": f"renewed[{kind}]={count} != renewed events {ent_renewed[owner][kind]}",
            })
    for owner in player_ids:
        for kind, count in sorted(ent_renewed[owner].items()):
            if world.renewed.get((owner, kind), 0) != count:
                errors.append({
                    "code": "renewed_counter_mismatch",
                    "scope": f"player:{owner}",
                    "detail": f"renewed events[{kind}]={count} != world.renewed {world.renewed.get((owner, kind), 0)}",
                })
    for (owner, kind), count in sorted(world.losses.items()):
        if ent_deaths[owner][kind] != count:
            errors.append({
                "code": "losses_counter_mismatch",
                "scope": f"player:{owner}",
                "detail": f"losses[{kind}]={count} != death events {ent_deaths[owner][kind]}",
            })
    for owner in player_ids:
        for kind, count in sorted(ent_deaths[owner].items()):
            if world.losses.get((owner, kind), 0) != count:
                errors.append({
                    "code": "losses_counter_mismatch",
                    "scope": f"player:{owner}",
                    "detail": f"death events[{kind}]={count} != world.losses {world.losses.get((owner, kind), 0)}",
                })

    # Verify techs and active queues against world state.
    for pid in player_ids:
        p = world.players[pid]
        if researched_techs[pid] != list(p.techs):
            errors.append({
                "code": "techs_mismatch",
                "scope": f"player:{pid}",
                "detail": f"player techs {list(p.techs)} != replayed {researched_techs[pid]}",
            })
    for uid, unit in world.units.items():
        tracked = active_queues.get(uid, [])
        actual_costs = [_vec(job.spent) for job in unit.queue]
        tracked_costs = [c for _, c in tracked]
        if actual_costs != tracked_costs:
            errors.append({
                "code": "queue_mismatch",
                "scope": f"player:{unit.owner}",
                "detail": f"unit {uid} active queue costs {actual_costs} != event-tracked {tracked_costs}",
            })
    for uid, tracked in active_queues.items():
        if tracked and uid not in world.units:
            owner = registry.get(uid, {}).get("owner")
            errors.append({
                "code": "orphan_queue",
                "scope": f"player:{owner}",
                "detail": f"dead unit {uid} still has {len(tracked)} un-interrupted tracked jobs",
            })

    return {
        "registry": registry,
        "ent_initial": ent_initial,
        "ent_trained": ent_trained,
        "ent_foundations": ent_foundations,
        "ent_direct_spawn": ent_direct_spawn,
        "ent_constructed": ent_constructed,
        "ent_renewed": ent_renewed,
        "ent_upgraded_in": ent_upgraded_in,
        "ent_upgraded_out": ent_upgraded_out,
        "ent_deaths": ent_deaths,
        "removed_by_owner": removed_by_owner,
        "upgrades_log": upgrades_log,
        "ev_spent": ev_spent,
        "ev_refund": ev_refund,
        "ev_delivered": ev_delivered,
        "ev_interrupted": ev_interrupted,
        "spent_cat": spent_cat,
        "cancel_count": cancel_count,
        "cancel_by_item": cancel_by_item,
        "boarded_counts": boarded_counts,
        "unloaded_counts": unloaded_counts,
        "destroyed_carriers_by_owner": destroyed_carriers_by_owner,
        "carrier_lost_by_owner": carrier_lost_by_owner,
        "unknown_source_dmg": unknown_source_dmg,
        "dmg_dealt_total": dmg_dealt_total,
        "dmg_dealt_enemy": dmg_dealt_enemy,
        "dmg_dealt_ff": dmg_dealt_ff,
        "dmg_dealt_splash": dmg_dealt_splash,
        "dmg_dealt_cat": dmg_dealt_cat,
        "dmg_dealt_attacker": dmg_dealt_attacker,
        "dmg_dealt_attacker_vkind": dmg_dealt_attacker_vkind,
        "dmg_dealt_attacker_vgroup": dmg_dealt_attacker_vgroup,
        "dmg_dealt_vkind": dmg_dealt_vkind,
        "dmg_dealt_vgroup": dmg_dealt_vgroup,
        "dmg_dealt_vplayer": dmg_dealt_vplayer,
        "dmg_taken_total": dmg_taken_total,
        "dmg_taken_vkind": dmg_taken_vkind,
        "dmg_taken_vgroup": dmg_taken_vgroup,
        "dmg_taken_akind": dmg_taken_akind,
        "dmg_taken_aplayer": dmg_taken_aplayer,
        "kills_total": kills_total,
        "kills_enemy": kills_enemy,
        "kills_friendly": kills_friendly,
        "kills_vkind": kills_vkind,
        "kills_vgroup": kills_vgroup,
        "kills_reason": kills_reason,
        "kills_kkind": kills_kkind,
        "kills_vplayer": kills_vplayer,
        "deaths_total": deaths_total,
        "deaths_friendly": deaths_friendly,
        "deaths_reason": deaths_reason,
        "deaths_kind_reason": deaths_kind_reason,
        "deaths_kplayer": deaths_kplayer,
        "blocked_events": blocked_events,
        "blocked_units_ever": blocked_units_ever,
        "blocked_by_kind": blocked_by_kind,
        "sidestep_events": sidestep_events,
        "depleted_events": depleted_events,
        "rejected_orders": rejected_orders,
        "rejected_by_reason": rejected_by_reason,
    }


def _idle_time_note(world: World) -> dict:
    if world.tick == 0:
        return {"status": "zero_duration", "ticks": 0, "seconds": 0, "reason": "match has not advanced past tick 0"}
    return {"status": "unknown", "ticks": None, "seconds": None, "reason": _IDLE_TIME_REASON}


def _blocked_time_note(world: World) -> dict:
    if world.tick == 0:
        return {"status": "zero_duration", "ticks": 0, "seconds": 0, "reason": "match has not advanced past tick 0"}
    return {"status": "unknown", "ticks": None, "seconds": None, "reason": _BLOCKED_TIME_REASON}


def summarize(world: World, *, partial: bool = False) -> dict:
    """Return a JSON-serializable referee reconciliation report for ``world``.

    Raises ``ValueError`` when tracing is disabled or ``world.events`` is
    truncated/cleared (e.g. by ``sim.batch``), unless ``partial=True`` is
    passed. In partial mode, trace-dependent fields are explicitly ``None``
    instead of defaulting to ``0``.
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
        unknowns.append({
            "kind": "event_trace",
            "status": trace_info["status"],
            "reason": "trace-dependent metrics omitted as null rather than defaulted to 0",
        })

    replayed = _replay_trace(world, errors, unknowns) if trace_ok else None

    outcome = world.outcome or {"status": "running", "winners": []}
    winners = list(outcome["winners"])
    winners_set = set(winners)
    player_ids = sorted(world.players)
    own_units: dict[int, list] = {pid: [] for pid in player_ids}
    for unit in world.units.values():
        if unit.owner in own_units:
            own_units[unit.owner].append(unit)
        else:
            errors.append({
                "code": "unit_unknown_owner",
                "scope": "entities",
                "detail": f"unit {unit.id} has unknown owner {unit.owner}",
            })

    players_out: dict[str, dict] = {}
    player_check_flags = {k: True for k in ("economy", "cargo", "entities", "population", "carriers", "queues", "damage")}

    # Pre-check living carrier passenger counts.
    living_inside_by_carrier = defaultdict(list)
    for unit in world.units.values():
        if unit.inside:
            living_inside_by_carrier[unit.inside].append(unit)

    for pid in player_ids:
        p = world.players[pid]
        units = own_units[pid]

        # 1. Population, housing, and entity state invariants.
        expected_pop = 0
        expected_housing = 0
        expected_reserved = 0
        queued_active_vec = ZERO_VEC
        for u in units:
            spec = _spec(world, pid, u.kind)
            if spec is None:
                errors.append({"code": "unknown_unit_kind", "scope": f"player:{pid}", "detail": f"unknown kind {u.kind} on {u.id}"})
                player_check_flags["entities"] = False
                continue
            expected_pop += spec.pop
            if not u.builders_needed:
                expected_housing += spec.housing
            for job in u.queue:
                expected_reserved += job.pop
                queued_active_vec = _add_vec(queued_active_vec, _vec(job.spent))
            if not isfinite(u.hp) or u.hp <= 0 or u.hp > spec.hp + 1e-5:
                errors.append({"code": "invalid_unit_hp", "scope": f"player:{pid}", "detail": f"unit {u.id} hp={u.hp} outside (0, {spec.hp}]"})
                player_check_flags["entities"] = False
            if u.inside:
                host = world.units.get(u.inside)
                if host is None or host.owner != pid:
                    errors.append({"code": "invalid_carrier", "scope": f"player:{pid}", "detail": f"unit {u.id} inside invalid carrier {u.inside}"})
                    player_check_flags["carriers"] = False
            if u.cargo < 0 or (u.cargo > 0 and u.cargo_kind not in RESOURCES):
                errors.append({"code": "invalid_cargo", "scope": f"player:{pid}", "detail": f"unit {u.id} invalid cargo {u.cargo_kind}={u.cargo}"})
                player_check_flags["cargo"] = False
            passengers = living_inside_by_carrier.get(u.id, ())
            if trace_ok:
                spawned_garrison = replayed["registry"].get(u.id, {}).get("garrison", 0)
                if u.capacity_used != spawned_garrison + len(passengers):
                    errors.append({
                        "code": "carrier_capacity_mismatch",
                        "scope": f"player:{pid}",
                        "detail": f"carrier {u.id} capacity_used={u.capacity_used} != garrison({spawned_garrison})+passengers({len(passengers)})",
                    })
                    player_check_flags["carriers"] = False
            elif u.capacity_used < len(passengers):
                errors.append({
                    "code": "carrier_capacity_mismatch",
                    "scope": f"player:{pid}",
                    "detail": f"carrier {u.id} capacity_used={u.capacity_used} < living passengers {len(passengers)}",
                })
                player_check_flags["carriers"] = False

        if p.pop != expected_pop:
            errors.append({"code": "population_mismatch", "scope": f"player:{pid}", "detail": f"pop={p.pop} != {expected_pop}"})
            player_check_flags["population"] = False
        if p.reserved != expected_reserved:
            errors.append({"code": "reserved_population_mismatch", "scope": f"player:{pid}", "detail": f"reserved={p.reserved} != {expected_reserved}"})
            player_check_flags["population"] = False
        if p.housing != expected_housing:
            errors.append({"code": "housing_mismatch", "scope": f"player:{pid}", "detail": f"housing={p.housing} != {expected_housing}"})
            player_check_flags["population"] = False

        # 2. Economy & Cargo reconciliation (including optional trade_in/trade_out/objective_in).
        unclassified = sorted(k for k in p.totals if k not in KNOWN_TOTALS)
        for key in unclassified:
            errors.append({
                "code": "unclassified_total_ledger",
                "scope": f"player:{pid}",
                "detail": f"unknown ledger key {key!r} in player.totals",
            })
            player_check_flags["economy"] = False
        for key, vals in p.totals.items():
            vec = _vec(vals)
            if any(v < 0 for v in vec):
                errors.append({"code": "negative_total", "scope": f"player:{pid}", "detail": f"negative value in totals[{key!r}]={vec}"})
                player_check_flags["economy"] = False

        initial_stock = _vec(p.slot.stock)
        actual_stock = _vec(p.stock)
        spent = _vec(p.totals.get("spent"))
        refund = _vec(p.totals.get("refund"))
        collected = _vec(p.totals.get("collected"))
        delivered = _vec(p.totals.get("delivered"))
        cargo_lost = _vec(p.totals.get("lost"))
        interrupted = _vec(p.totals.get("interrupted"))
        trade_in = _vec(p.totals.get("trade_in"))
        trade_out = _vec(p.totals.get("trade_out"))
        objective_in = _vec(p.totals.get("objective_in"))
        optional_present = {k: k in p.totals for k in OPTIONAL_TOTALS}

        carrying_counts = [0, 0, 0, 0]
        for u in units:
            if u.cargo and u.cargo_kind in RESOURCES:
                carrying_counts[RESOURCES.index(u.cargo_kind)] += int(u.cargo)
        carrying = tuple(carrying_counts)

        expected_stock = tuple(
            initial_stock[i]
            + delivered[i]
            + refund[i]
            + trade_in[i]
            + objective_in[i]
            - spent[i]
            - trade_out[i]
            for i in range(len(RESOURCES))
        )
        stock_diff = _sub_vec(actual_stock, expected_stock)
        cargo_diff = tuple(
            collected[i] - (delivered[i] + carrying[i] + cargo_lost[i])
            for i in range(len(RESOURCES))
        )
        econ_balanced = not unclassified
        if any(v < 0 for v in actual_stock):
            errors.append({"code": "negative_stock", "scope": f"player:{pid}", "detail": f"negative stock {actual_stock}"})
            econ_balanced = False
            player_check_flags["economy"] = False
        if stock_diff != ZERO_VEC:
            errors.append({"code": "stock_imbalance", "scope": f"player:{pid}", "detail": f"stock {actual_stock} != expected {expected_stock}"})
            econ_balanced = False
            player_check_flags["economy"] = False
        if cargo_diff != ZERO_VEC:
            errors.append({"code": "cargo_imbalance", "scope": f"player:{pid}", "detail": f"collected {collected} != delivered+carrying+lost ({cargo_diff})"})
            econ_balanced = False
            player_check_flags["cargo"] = False

        if trace_ok:
            ev_s = replayed["ev_spent"][pid]
            ev_r = replayed["ev_refund"][pid]
            ev_d = replayed["ev_delivered"][pid]
            ev_i = replayed["ev_interrupted"][pid]
            for name, ev_v, tot_v in (
                ("spent", ev_s, spent),
                ("refund", ev_r, refund),
                ("delivered", ev_d, delivered),
                ("interrupted", ev_i, interrupted),
            ):
                if ev_v != tot_v:
                    errors.append({
                        "code": f"event_{name}_mismatch",
                        "scope": f"player:{pid}",
                        "detail": f"event {name} {ev_v} != player.totals[{name!r}] {tot_v}",
                    })
                    econ_balanced = False
                    player_check_flags["economy"] = False
            spent_by_category = {cat: _res_map(v) for cat, v in replayed["spent_cat"][pid].items()}
            cancellations = {
                "count": replayed["cancel_count"][pid],
                "refund": _res_map(ev_r),
                "by_item": dict(sorted(replayed["cancel_by_item"][pid].items())),
            }
            event_totals = {
                "spent": _res_map(ev_s),
                "refund": _res_map(ev_r),
                "delivered": _res_map(ev_d),
                "interrupted": _res_map(ev_i),
            }
        else:
            spent_by_category = None
            cancellations = None
            event_totals = None

        economy_out = {
            "initial_stock": _res_map(initial_stock),
            "stock": _res_map(actual_stock),
            "expected_stock": _res_map(expected_stock),
            "stock_diff": _res_map(stock_diff),
            "collected": _res_map(collected),
            "delivered": _res_map(delivered),
            "carrying": _res_map(carrying),
            "cargo_lost": _res_map(cargo_lost),
            "cargo_diff": _res_map(cargo_diff),
            "spent": _res_map(spent),
            "refund": _res_map(refund),
            "net_spent": _res_map(_sub_vec(spent, refund)),
            "interrupted": _res_map(interrupted),
            "queued_active": _res_map(queued_active_vec),
            "trade_in": _res_map(trade_in),
            "trade_out": _res_map(trade_out),
            "objective_in": _res_map(objective_in),
            "optional_ledgers": optional_present,
            "spent_by_category": spent_by_category,
            "cancellations": cancellations,
            "event_totals": event_totals,
            "balanced": econ_balanced,
        }
        if unclassified:
            economy_out["unclassified_totals"] = {k: _res_map(_vec(p.totals[k])) for k in unclassified}

        # 3. HP grouping and surviving entity inventory.
        alive_by_kind = Counter(u.kind for u in units)
        alive_units = 0
        alive_buildings = 0
        alive_foundations = 0
        alive_renewing = 0
        hp_total = 0.0
        max_hp_total = 0.0
        hp_value_total = 0.0
        hp_cat = {
            "units": {"count": 0, "hp": 0.0, "max_hp": 0.0, "value": 0.0},
            "buildings": {"count": 0, "hp": 0.0, "max_hp": 0.0, "value": 0.0},
        }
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
            cat_key = "buildings" if is_b else "units"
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
            for bucket in (hp_cat[cat_key], hp_group[group], hp_kind[u.kind]):
                bucket["count"] += 1
                bucket["hp"] += u.hp
                bucket["max_hp"] += max_hp
                bucket["value"] += val

        hp_out = {
            "total": _num(hp_total),
            "max_total": _num(max_hp_total),
            "hp_value": _num(round(hp_value_total, 4)),
            "by_category": {
                k: {
                    "count": v["count"],
                    "hp": _num(v["hp"]),
                    "max_hp": _num(v["max_hp"]),
                    "value": _num(round(v["value"], 4)),
                }
                for k, v in hp_cat.items()
            },
            "by_group": {
                k: {
                    "count": v["count"],
                    "hp": _num(v["hp"]),
                    "max_hp": _num(v["max_hp"]),
                    "value": _num(round(v["value"], 4)),
                }
                for k, v in sorted(hp_group.items())
            },
            "by_kind": {
                k: {
                    "group": (_spec(world, pid, k).group if _spec(world, pid, k) else "unknown"),
                    "is_building": bool(_spec(world, pid, k).footprint) if _spec(world, pid, k) else False,
                    "count": v["count"],
                    "hp": _num(v["hp"]),
                    "max_hp": _num(v["max_hp"]),
                    "value": _num(round(v["value"], 4)),
                    "foundations": v["foundations"],
                }
                for k, v in sorted(hp_kind.items())
            },
        }

        # 4. Entity lifecycle reconciliation (initial + produced/built + upgrades - deaths - removed == alive).
        world_prod = {k: n for (o, k), n in world.produced.items() if o == pid and n}
        world_cons = {k: n for (o, k), n in world.constructed.items() if o == pid and n}
        world_ren = {k: n for (o, k), n in world.renewed.items() if o == pid and n}
        world_loss = {k: n for (o, k), n in world.losses.items() if o == pid and n}

        if trace_ok:
            all_kinds = sorted(
                set(alive_by_kind)
                | set(replayed["ent_initial"][pid])
                | set(replayed["ent_trained"][pid])
                | set(replayed["ent_foundations"][pid])
                | set(replayed["ent_direct_spawn"][pid])
                | set(replayed["ent_constructed"][pid])
                | set(replayed["ent_renewed"][pid])
                | set(replayed["ent_upgraded_in"][pid])
                | set(replayed["ent_upgraded_out"][pid])
                | set(replayed["ent_deaths"][pid])
                | set(replayed["removed_by_owner"][pid])
                | set(world_prod)
                | set(world_cons)
                | set(world_ren)
                | set(world_loss)
            )
            by_kind_ent = {}
            ent_balanced = True
            for kind in all_kinds:
                init_n = replayed["ent_initial"][pid][kind]
                tr_n = replayed["ent_trained"][pid][kind]
                fn_n = replayed["ent_foundations"][pid][kind]
                ds_n = replayed["ent_direct_spawn"][pid][kind]
                co_n = replayed["ent_constructed"][pid][kind]
                rn_n = replayed["ent_renewed"][pid][kind]
                up_in = replayed["ent_upgraded_in"][pid][kind]
                up_out = replayed["ent_upgraded_out"][pid][kind]
                d_n = replayed["ent_deaths"][pid][kind]
                rm_n = replayed["removed_by_owner"][pid][kind]
                al_n = alive_by_kind[kind]
                expected_al = init_n + tr_n + fn_n + ds_n + up_in - up_out - d_n
                kind_ok = (al_n == expected_al) and (rm_n == 0)
                if not kind_ok:
                    ent_balanced = False
                    player_check_flags["entities"] = False
                spec = _spec(world, pid, kind)
                by_kind_ent[kind] = {
                    "group": spec.group if spec is not None else "unknown",
                    "is_building": bool(spec.footprint) if spec is not None else False,
                    "initial": init_n,
                    "trained": tr_n,
                    "foundations": fn_n,
                    "direct_spawn": ds_n,
                    "constructed": co_n,
                    "renewed": rn_n,
                    "upgraded_in": up_in,
                    "upgraded_out": up_out,
                    "deaths": d_n,
                    "removed": rm_n,
                    "alive": al_n,
                    "expected_alive": expected_al,
                    "balanced": kind_ok,
                }
            entities_out = {
                "summary": {
                    "initial": sum(replayed["ent_initial"][pid].values()),
                    "trained": sum(replayed["ent_trained"][pid].values()),
                    "foundations": sum(replayed["ent_foundations"][pid].values()),
                    "direct_spawn": sum(replayed["ent_direct_spawn"][pid].values()),
                    "constructed": sum(replayed["ent_constructed"][pid].values()),
                    "renewed": sum(replayed["ent_renewed"][pid].values()),
                    "upgraded": sum(replayed["ent_upgraded_out"][pid].values()),
                    "deaths": sum(replayed["ent_deaths"][pid].values()),
                    "removed": sum(replayed["removed_by_owner"][pid].values()),
                    "alive": len(units),
                    "alive_units": alive_units,
                    "alive_buildings": alive_buildings,
                    "alive_foundations": alive_foundations,
                    "alive_renewing": alive_renewing,
                    "balanced": ent_balanced,
                },
                "by_kind": by_kind_ent,
                "upgrades": replayed["upgrades_log"][pid],
            }
        else:
            all_kinds = sorted(set(alive_by_kind) | set(world_prod) | set(world_cons) | set(world_ren) | set(world_loss))
            by_kind_ent = {}
            for kind in all_kinds:
                spec = _spec(world, pid, kind)
                by_kind_ent[kind] = {
                    "group": spec.group if spec is not None else "unknown",
                    "is_building": bool(spec.footprint) if spec is not None else False,
                    "initial": None,
                    "trained": world_prod.get(kind, 0),
                    "foundations": None,
                    "direct_spawn": None,
                    "constructed": world_cons.get(kind, 0),
                    "renewed": world_ren.get(kind, 0),
                    "upgraded_in": None,
                    "upgraded_out": None,
                    "deaths": world_loss.get(kind, 0),
                    "removed": None,
                    "alive": alive_by_kind[kind],
                    "expected_alive": None,
                    "balanced": None,
                }
            entities_out = {
                "summary": {
                    "initial": None,
                    "trained": sum(world_prod.values()),
                    "foundations": None,
                    "direct_spawn": None,
                    "constructed": sum(world_cons.values()),
                    "renewed": sum(world_ren.values()),
                    "upgraded": None,
                    "deaths": sum(world_loss.values()),
                    "removed": None,
                    "alive": len(units),
                    "alive_units": alive_units,
                    "alive_buildings": alive_buildings,
                    "alive_foundations": alive_foundations,
                    "alive_renewing": alive_renewing,
                    "balanced": None,
                },
                "by_kind": by_kind_ent,
                "upgrades": None,
            }

        # 5. Combat (damage dealt/taken, building damage, kills, deaths & loss value).
        loss_vec = ZERO_VEC
        for kind, count in (replayed["ent_deaths"][pid].items() if trace_ok else world_loss.items()):
            spec = _spec(world, pid, kind)
            if spec is not None:
                loss_vec = _add_vec(loss_vec, tuple(c * count for c in spec.cost))

        if trace_ok:
            by_attacker_kind = {}
            buildings_dmg = {}
            for akind, bucket in sorted(replayed["dmg_dealt_attacker"][pid].items()):
                aspec = _spec(world, pid, akind)
                is_b = bool(aspec.footprint) if aspec is not None else False
                entry = {
                    "group": aspec.group if aspec is not None else "unknown",
                    "is_building": is_b,
                    **_fin_dmg(bucket),
                    "by_victim_kind": {
                        vk: _fin_dmg(vb)
                        for vk, vb in sorted(replayed["dmg_dealt_attacker_vkind"][pid][akind].items())
                    },
                    "by_victim_group": {
                        vg: _fin_dmg(vb)
                        for vg, vb in sorted(replayed["dmg_dealt_attacker_vgroup"][pid][akind].items())
                    },
                }
                by_attacker_kind[akind] = entry
                if is_b:
                    buildings_dmg[akind] = {
                        **_fin_dmg(bucket),
                        "by_victim_kind": entry["by_victim_kind"],
                        "by_victim_group": entry["by_victim_group"],
                    }
            cat_out = {
                "units": _fin_dmg(replayed["dmg_dealt_cat"][pid]["units"]),
                "buildings": _fin_dmg(replayed["dmg_dealt_cat"][pid]["buildings"]),
            }
            if replayed["dmg_dealt_cat"][pid]["unknown"]["hits"]:
                cat_out["unknown"] = _fin_dmg(replayed["dmg_dealt_cat"][pid]["unknown"])
            combat_out = {
                "damage_dealt": {
                    "total": _fin_dmg(replayed["dmg_dealt_total"][pid]),
                    "enemy": _fin_dmg(replayed["dmg_dealt_enemy"][pid]),
                    "friendly_fire": _fin_dmg(replayed["dmg_dealt_ff"][pid]),
                    "splash": _fin_dmg(replayed["dmg_dealt_splash"][pid]),
                    "by_category": cat_out,
                    "buildings": buildings_dmg,
                    "by_attacker_kind": by_attacker_kind,
                    "by_victim_kind": {
                        k: _fin_dmg(v) for k, v in sorted(replayed["dmg_dealt_vkind"][pid].items())
                    },
                    "by_victim_group": {
                        k: _fin_dmg(v) for k, v in sorted(replayed["dmg_dealt_vgroup"][pid].items())
                    },
                    "by_victim_player": {
                        k: _fin_dmg(v) for k, v in sorted(replayed["dmg_dealt_vplayer"][pid].items())
                    },
                },
                "damage_taken": {
                    "total": _fin_dmg(replayed["dmg_taken_total"][pid]),
                    "by_victim_kind": {
                        k: _fin_dmg(v) for k, v in sorted(replayed["dmg_taken_vkind"][pid].items())
                    },
                    "by_victim_group": {
                        k: _fin_dmg(v) for k, v in sorted(replayed["dmg_taken_vgroup"][pid].items())
                    },
                    "by_attacker_kind": {
                        k: _fin_dmg(v) for k, v in sorted(replayed["dmg_taken_akind"][pid].items())
                    },
                    "by_attacker_player": {
                        k: _fin_dmg(v) for k, v in sorted(replayed["dmg_taken_aplayer"][pid].items())
                    },
                },
                "kills": {
                    "total": replayed["kills_total"][pid],
                    "enemy": replayed["kills_enemy"][pid],
                    "friendly": replayed["kills_friendly"][pid],
                    "by_victim_kind": dict(sorted(replayed["kills_vkind"][pid].items())),
                    "by_victim_group": dict(sorted(replayed["kills_vgroup"][pid].items())),
                    "by_reason": dict(sorted(replayed["kills_reason"][pid].items())),
                    "by_killer_kind": dict(sorted(replayed["kills_kkind"][pid].items())),
                    "by_victim_player": dict(sorted(replayed["kills_vplayer"][pid].items())),
                },
                "deaths": {
                    "total": replayed["deaths_total"][pid],
                    "friendly": replayed["deaths_friendly"][pid],
                    "by_kind": dict(sorted(replayed["ent_deaths"][pid].items())),
                    "by_reason": dict(sorted(replayed["deaths_reason"][pid].items())),
                    "by_kind_and_reason": {
                        k: dict(sorted(v.items()))
                        for k, v in sorted(replayed["deaths_kind_reason"][pid].items())
                    },
                    "by_killer_player": dict(sorted(replayed["deaths_kplayer"][pid].items())),
                    "loss_cost": _res_map(loss_vec),
                    "loss_value": sum(loss_vec),
                },
            }
        else:
            combat_out = {
                "damage_dealt": None,
                "damage_taken": None,
                "kills": None,
                "deaths": {
                    "total": sum(world_loss.values()),
                    "friendly": None,
                    "by_kind": dict(sorted(world_loss.items())),
                    "by_reason": None,
                    "by_kind_and_reason": None,
                    "by_killer_player": None,
                    "loss_cost": _res_map(loss_vec),
                    "loss_value": sum(loss_vec),
                },
            }

        # 6. Carriers & transport summary.
        inside_now = [u for u in units if u.inside]
        inside_by_kind = Counter(u.kind for u in inside_now)
        if trace_ok:
            destroyed_list = [
                {
                    "id": item["id"],
                    "kind": item["kind"],
                    "tick": item["tick"],
                    "passengers_lost": item["passengers_lost"],
                    "passenger_kinds": dict(sorted(item["passenger_kinds"].items())),
                    "source": item["source"],
                }
                for item in replayed["destroyed_carriers_by_owner"][pid]
            ]
            carriers_out = {
                "boarded": replayed["boarded_counts"][pid],
                "unloaded": replayed["unloaded_counts"][pid],
                "currently_inside": len(inside_now),
                "currently_inside_by_kind": dict(sorted(inside_by_kind.items())),
                "carrier_lost_deaths": sum(replayed["carrier_lost_by_owner"][pid].values()),
                "carrier_lost_by_kind": dict(sorted(replayed["carrier_lost_by_owner"][pid].items())),
                "destroyed_carriers": destroyed_list,
            }
        else:
            carriers_out = {
                "boarded": None,
                "unloaded": None,
                "currently_inside": len(inside_now),
                "currently_inside_by_kind": dict(sorted(inside_by_kind.items())),
                "carrier_lost_deaths": None,
                "carrier_lost_by_kind": None,
                "destroyed_carriers": None,
            }

        # 7. Idle & stuck forces (exact snapshot + event counts, explicit unknown for durations).
        depots = {
            (spec.medium, res)
            for u in units
            if not u.builders_needed
            for spec in (_spec(world, pid, u.kind),)
            if spec is not None
            for res in spec.accepts
        }
        active_finish_targets = {
            u.order.target for u in units if not u.inside and u.order.verb == "finish"
        }
        end_idle = []
        end_idle_workers = 0
        end_idle_military = 0
        end_idle_by_kind = Counter()
        end_blocked = []
        end_blocked_by_kind = Counter()
        stalled_foundations = []
        stranded_gatherers = []
        for u in units:
            spec = _spec(world, pid, u.kind)
            if spec is None:
                continue
            if spec.footprint:
                if u.builders_needed and not u.renewing and u.id not in active_finish_targets:
                    stalled_foundations.append(u.id)
                continue
            if u.inside:
                continue
            if u.order.verb == "idle":
                end_idle.append(u.id)
                end_idle_by_kind[u.kind] += 1
                if spec.gathers:
                    end_idle_workers += 1
                else:
                    end_idle_military += 1
            if u.blocked > 0:
                end_blocked_by_kind[u.kind] += 1
                end_blocked.append({
                    "id": u.id,
                    "kind": u.kind,
                    "verb": u.order.verb,
                    "blocked_ticks": u.blocked,
                    "blocked_s": _num(u.blocked / world.hz),
                })
            if u.order.verb == "gather" and u.returning and u.cargo > 0 and (spec.medium, u.cargo_kind) not in depots:
                stranded_gatherers.append(u.id)

        idle_stuck_out = {
            "end_idle_units": len(end_idle),
            "end_idle_workers": end_idle_workers,
            "end_idle_military": end_idle_military,
            "end_idle_by_kind": dict(sorted(end_idle_by_kind.items())),
            "end_idle_ids": sorted(end_idle),
            "end_blocked_units": len(end_blocked),
            "end_blocked_by_kind": dict(sorted(end_blocked_by_kind.items())),
            "end_blocked": sorted(end_blocked, key=lambda r: r["id"]),
            "end_stalled_foundations": len(stalled_foundations),
            "end_stalled_foundation_ids": sorted(stalled_foundations),
            "end_stranded_gatherers": len(stranded_gatherers),
            "end_stranded_gatherer_ids": sorted(stranded_gatherers),
            "blocked_events": replayed["blocked_events"][pid] if trace_ok else None,
            "blocked_units_ever": len(replayed["blocked_units_ever"][pid]) if trace_ok else None,
            "blocked_events_by_kind": dict(sorted(replayed["blocked_by_kind"][pid].items())) if trace_ok else None,
            "sidestep_events": replayed["sidestep_events"][pid] if trace_ok else None,
            "depleted_events": replayed["depleted_events"][pid] if trace_ok else None,
            "rejected_orders": replayed["rejected_orders"][pid] if trace_ok else None,
            "rejected_by_reason": dict(sorted(replayed["rejected_by_reason"][pid].items())) if trace_ok else None,
            "idle_time": _idle_time_note(world),
            "blocked_time_total": _blocked_time_note(world),
        }

        players_out[str(pid)] = {
            "id": pid,
            "team": p.slot.team,
            "side": _side_key(p.slot),
            "civ": p.slot.civ,
            "age": p.age,
            "era_s": {str(age): _num(t / world.hz) for age, t in sorted(world.ages.get(pid, {}).items())},
            "techs": list(p.techs),
            "defeated": bool(p.defeated),
            "winner": pid in winners_set,
            "population": {
                "current": p.pop,
                "reserved": p.reserved,
                "housing": p.housing,
                "limit": p.limit,
                "cap": p.slot.cap,
                "peak": world.peak_pop.get(pid, 0),
            },
            "economy": economy_out,
            "entities": entities_out,
            "hp": hp_out,
            "combat": combat_out,
            "carriers": carriers_out,
            "idle_and_stuck": idle_stuck_out,
        }

    # Team / side aggregation (supports arbitrary teams, solos, and non-contiguous seat IDs).
    side_members: dict[str, list[int]] = defaultdict(list)
    side_meta: dict[str, tuple[tuple[int, int], int, int | None]] = {}
    for pid in player_ids:
        slot = world.players[pid].slot
        sk = _side_key(slot)
        side_members[sk].append(pid)
        side_meta[sk] = (_side_order(slot), slot.side, slot.team)

    teams_out: dict[str, dict] = {}
    for sk, (_, side_id, team_id) in sorted(side_meta.items(), key=lambda kv: kv[1][0]):
        members = side_members[sk]
        p_rows = [players_out[str(pid)] for pid in members]
        active_members = [pid for pid in members if not world.players[pid].defeated]
        defeated_members = [pid for pid in members if world.players[pid].defeated]

        def sum_res(field: str) -> dict[str, int]:
            acc = ZERO_VEC
            for row in p_rows:
                m = row["economy"][field]
                acc = _add_vec(acc, (m["food"], m["wood"], m["gold"], m["stone"]))
            return _res_map(acc)

        team_hp_cat = {
            cat: {
                "count": sum(r["hp"]["by_category"][cat]["count"] for r in p_rows),
                "hp": _num(sum(r["hp"]["by_category"][cat]["hp"] for r in p_rows)),
                "max_hp": _num(sum(r["hp"]["by_category"][cat]["max_hp"] for r in p_rows)),
                "value": _num(round(sum(r["hp"]["by_category"][cat]["value"] for r in p_rows), 4)),
            }
            for cat in ("units", "buildings")
        }
        team_hp_group = defaultdict(lambda: {"count": 0, "hp": 0.0, "max_hp": 0.0, "value": 0.0})
        team_hp_kind = defaultdict(lambda: {"count": 0, "hp": 0.0, "max_hp": 0.0, "value": 0.0, "foundations": 0})
        for r in p_rows:
            for g, v in r["hp"]["by_group"].items():
                team_hp_group[g]["count"] += v["count"]
                team_hp_group[g]["hp"] += v["hp"]
                team_hp_group[g]["max_hp"] += v["max_hp"]
                team_hp_group[g]["value"] += v["value"]
            for k, v in r["hp"]["by_kind"].items():
                team_hp_kind[k]["count"] += v["count"]
                team_hp_kind[k]["hp"] += v["hp"]
                team_hp_kind[k]["max_hp"] += v["max_hp"]
                team_hp_kind[k]["value"] += v["value"]
                team_hp_kind[k]["foundations"] += v["foundations"]

        team_loss_vec = ZERO_VEC
        for r in p_rows:
            lc = r["combat"]["deaths"]["loss_cost"]
            team_loss_vec = _add_vec(team_loss_vec, (lc["food"], lc["wood"], lc["gold"], lc["stone"]))

        if trace_ok:
            t_dealt_total = _new_dmg()
            t_dealt_enemy = _new_dmg()
            t_dealt_ff = _new_dmg()
            t_dealt_splash = _new_dmg()
            t_dealt_cat = {"units": _new_dmg(), "buildings": _new_dmg(), "unknown": _new_dmg()}
            t_dealt_attacker = defaultdict(_new_dmg)
            t_dealt_a_vkind = defaultdict(lambda: defaultdict(_new_dmg))
            t_dealt_a_vgroup = defaultdict(lambda: defaultdict(_new_dmg))
            t_dealt_buildings = defaultdict(_new_dmg)
            t_dealt_b_vkind = defaultdict(lambda: defaultdict(_new_dmg))
            t_dealt_b_vgroup = defaultdict(lambda: defaultdict(_new_dmg))
            t_dealt_vkind = defaultdict(_new_dmg)
            t_dealt_vgroup = defaultdict(_new_dmg)
            t_taken_total = _new_dmg()
            t_taken_vkind = defaultdict(_new_dmg)
            t_taken_vgroup = defaultdict(_new_dmg)
            t_kills_reason = Counter()
            t_deaths_reason = Counter()
            for pid in members:
                _merge_dmg(t_dealt_total, replayed["dmg_dealt_total"][pid])
                _merge_dmg(t_dealt_enemy, replayed["dmg_dealt_enemy"][pid])
                _merge_dmg(t_dealt_ff, replayed["dmg_dealt_ff"][pid])
                _merge_dmg(t_dealt_splash, replayed["dmg_dealt_splash"][pid])
                _merge_dmg(t_dealt_cat["units"], replayed["dmg_dealt_cat"][pid]["units"])
                _merge_dmg(t_dealt_cat["buildings"], replayed["dmg_dealt_cat"][pid]["buildings"])
                _merge_dmg(t_dealt_cat["unknown"], replayed["dmg_dealt_cat"][pid]["unknown"])
                for akind, b in replayed["dmg_dealt_attacker"][pid].items():
                    _merge_dmg(t_dealt_attacker[akind], b)
                    for vk, vb in replayed["dmg_dealt_attacker_vkind"][pid][akind].items():
                        _merge_dmg(t_dealt_a_vkind[akind][vk], vb)
                    for vg, vb in replayed["dmg_dealt_attacker_vgroup"][pid][akind].items():
                        _merge_dmg(t_dealt_a_vgroup[akind][vg], vb)
                    aspec = _spec(world, pid, akind)
                    if aspec is not None and aspec.footprint:
                        _merge_dmg(t_dealt_buildings[akind], b)
                        for vk, vb in replayed["dmg_dealt_attacker_vkind"][pid][akind].items():
                            _merge_dmg(t_dealt_b_vkind[akind][vk], vb)
                        for vg, vb in replayed["dmg_dealt_attacker_vgroup"][pid][akind].items():
                            _merge_dmg(t_dealt_b_vgroup[akind][vg], vb)
                for vk, vb in replayed["dmg_dealt_vkind"][pid].items():
                    _merge_dmg(t_dealt_vkind[vk], vb)
                for vg, vb in replayed["dmg_dealt_vgroup"][pid].items():
                    _merge_dmg(t_dealt_vgroup[vg], vb)
                _merge_dmg(t_taken_total, replayed["dmg_taken_total"][pid])
                for vk, vb in replayed["dmg_taken_vkind"][pid].items():
                    _merge_dmg(t_taken_vkind[vk], vb)
                for vg, vb in replayed["dmg_taken_vgroup"][pid].items():
                    _merge_dmg(t_taken_vgroup[vg], vb)
                t_kills_reason.update(replayed["kills_reason"][pid])
                t_deaths_reason.update(replayed["deaths_reason"][pid])

            t_cat_out = {
                "units": _fin_dmg(t_dealt_cat["units"]),
                "buildings": _fin_dmg(t_dealt_cat["buildings"]),
            }
            if t_dealt_cat["unknown"]["hits"]:
                t_cat_out["unknown"] = _fin_dmg(t_dealt_cat["unknown"])
            team_combat = {
                "damage_dealt": {
                    "total": _fin_dmg(t_dealt_total),
                    "enemy": _fin_dmg(t_dealt_enemy),
                    "friendly_fire": _fin_dmg(t_dealt_ff),
                    "splash": _fin_dmg(t_dealt_splash),
                    "by_category": t_cat_out,
                    "buildings": {
                        bk: {
                            **_fin_dmg(bv),
                            "by_victim_kind": {
                                vk: _fin_dmg(vkb) for vk, vkb in sorted(t_dealt_b_vkind[bk].items())
                            },
                            "by_victim_group": {
                                vg: _fin_dmg(vgb) for vg, vgb in sorted(t_dealt_b_vgroup[bk].items())
                            },
                        }
                        for bk, bv in sorted(t_dealt_buildings.items())
                    },
                    "by_attacker_kind": {
                        ak: {
                            **_fin_dmg(av),
                            "by_victim_kind": {
                                vk: _fin_dmg(vkb) for vk, vkb in sorted(t_dealt_a_vkind[ak].items())
                            },
                            "by_victim_group": {
                                vg: _fin_dmg(vgb) for vg, vgb in sorted(t_dealt_a_vgroup[ak].items())
                            },
                        }
                        for ak, av in sorted(t_dealt_attacker.items())
                    },
                    "by_victim_kind": {k: _fin_dmg(v) for k, v in sorted(t_dealt_vkind.items())},
                    "by_victim_group": {k: _fin_dmg(v) for k, v in sorted(t_dealt_vgroup.items())},
                },
                "damage_taken": {
                    "total": _fin_dmg(t_taken_total),
                    "by_victim_kind": {k: _fin_dmg(v) for k, v in sorted(t_taken_vkind.items())},
                    "by_victim_group": {k: _fin_dmg(v) for k, v in sorted(t_taken_vgroup.items())},
                },
                "kills": {
                    "total": sum(r["combat"]["kills"]["total"] for r in p_rows),
                    "enemy": sum(r["combat"]["kills"]["enemy"] for r in p_rows),
                    "friendly": sum(r["combat"]["kills"]["friendly"] for r in p_rows),
                    "by_reason": dict(sorted(t_kills_reason.items())),
                },
                "deaths": {
                    "total": sum(r["combat"]["deaths"]["total"] for r in p_rows),
                    "by_reason": dict(sorted(t_deaths_reason.items())),
                    "loss_cost": _res_map(team_loss_vec),
                    "loss_value": sum(team_loss_vec),
                },
            }
            team_entities = {
                key: sum(r["entities"]["summary"][key] for r in p_rows)
                for key in (
                    "initial", "trained", "foundations", "direct_spawn", "constructed",
                    "renewed", "upgraded", "deaths", "removed", "alive", "alive_units", "alive_buildings",
                )
            }
            team_entities["balanced"] = all(r["entities"]["summary"]["balanced"] for r in p_rows)
        else:
            team_combat = {
                "damage_dealt": None,
                "damage_taken": None,
                "kills": None,
                "deaths": {
                    "total": sum(r["combat"]["deaths"]["total"] for r in p_rows),
                    "by_reason": None,
                    "loss_cost": _res_map(team_loss_vec),
                    "loss_value": sum(team_loss_vec),
                },
            }
            team_entities = {
                "initial": None,
                "trained": sum(r["entities"]["summary"]["trained"] for r in p_rows),
                "foundations": None,
                "direct_spawn": None,
                "constructed": sum(r["entities"]["summary"]["constructed"] for r in p_rows),
                "renewed": sum(r["entities"]["summary"]["renewed"] for r in p_rows),
                "upgraded": None,
                "deaths": sum(r["entities"]["summary"]["deaths"] for r in p_rows),
                "removed": None,
                "alive": sum(r["entities"]["summary"]["alive"] for r in p_rows),
                "alive_units": sum(r["entities"]["summary"]["alive_units"] for r in p_rows),
                "alive_buildings": sum(r["entities"]["summary"]["alive_buildings"] for r in p_rows),
                "balanced": None,
            }

        teams_out[sk] = {
            "side": side_id,
            "team": team_id,
            "players": members,
            "active_players": active_members,
            "defeated_players": defeated_members,
            "defeated": len(active_members) == 0,
            "winner": any(pid in winners_set for pid in members),
            "population": {
                "current": sum(r["population"]["current"] for r in p_rows),
                "reserved": sum(r["population"]["reserved"] for r in p_rows),
                "housing": sum(r["population"]["housing"] for r in p_rows),
                "limit": sum(r["population"]["limit"] for r in p_rows),
                "cap": sum(r["population"]["cap"] for r in p_rows),
            },
            "economy": {
                "initial_stock": sum_res("initial_stock"),
                "stock": sum_res("stock"),
                "collected": sum_res("collected"),
                "delivered": sum_res("delivered"),
                "carrying": sum_res("carrying"),
                "cargo_lost": sum_res("cargo_lost"),
                "spent": sum_res("spent"),
                "refund": sum_res("refund"),
                "net_spent": sum_res("net_spent"),
                "interrupted": sum_res("interrupted"),
                "trade_in": sum_res("trade_in"),
                "trade_out": sum_res("trade_out"),
                "objective_in": sum_res("objective_in"),
                "balanced": all(r["economy"]["balanced"] for r in p_rows),
            },
            "entities": team_entities,
            "hp": {
                "total": _num(sum(r["hp"]["total"] for r in p_rows)),
                "max_total": _num(sum(r["hp"]["max_total"] for r in p_rows)),
                "hp_value": _num(round(sum(r["hp"]["hp_value"] for r in p_rows), 4)),
                "by_category": team_hp_cat,
                "by_group": {
                    k: {
                        "count": v["count"],
                        "hp": _num(v["hp"]),
                        "max_hp": _num(v["max_hp"]),
                        "value": _num(round(v["value"], 4)),
                    }
                    for k, v in sorted(team_hp_group.items())
                },
                "by_kind": {
                    k: {
                        "count": v["count"],
                        "hp": _num(v["hp"]),
                        "max_hp": _num(v["max_hp"]),
                        "value": _num(round(v["value"], 4)),
                        "foundations": v["foundations"],
                    }
                    for k, v in sorted(team_hp_kind.items())
                },
            },
            "combat": team_combat,
            "idle_and_stuck": {
                "end_idle_units": sum(r["idle_and_stuck"]["end_idle_units"] for r in p_rows),
                "end_idle_workers": sum(r["idle_and_stuck"]["end_idle_workers"] for r in p_rows),
                "end_idle_military": sum(r["idle_and_stuck"]["end_idle_military"] for r in p_rows),
                "end_blocked_units": sum(r["idle_and_stuck"]["end_blocked_units"] for r in p_rows),
                "end_stalled_foundations": sum(r["idle_and_stuck"]["end_stalled_foundations"] for r in p_rows),
                "end_stranded_gatherers": sum(r["idle_and_stuck"]["end_stranded_gatherers"] for r in p_rows),
                "blocked_events": sum(r["idle_and_stuck"]["blocked_events"] for r in p_rows) if trace_ok else None,
                "idle_time": _idle_time_note(world),
                "blocked_time_total": _blocked_time_note(world),
            },
        }

    # Finalize reconciliation check statuses.
    error_codes = {e["code"] for e in errors}
    if error_codes & {"invalid_damage_event", "unknown_damage_target"}:
        player_check_flags["damage"] = False
    if error_codes & {"queue_mismatch", "orphan_queue", "cancel_empty_queue", "trained_empty_queue", "interrupted_empty_queue", "researched_not_queued", "refund_cost_mismatch"}:
        player_check_flags["queues"] = False
    if error_codes & {
        "duplicate_spawn", "unknown_owner", "unspawned_trained", "unspawned_foundation",
        "trained_spawn_mismatch", "constructed_unknown_unit", "unknown_or_duplicate_death",
        "death_state_mismatch", "removed_without_death", "entity_state_mismatch",
        "alive_without_spawn", "alive_after_death", "produced_counter_mismatch",
        "constructed_counter_mismatch", "renewed_counter_mismatch", "losses_counter_mismatch",
        "techs_mismatch", "unit_unknown_owner",
    }:
        player_check_flags["entities"] = False

    checks = {
        "trace": "ok" if trace_ok else trace_info["status"],
        "economy": "ok" if player_check_flags["economy"] else "error",
        "cargo": "ok" if player_check_flags["cargo"] else "error",
        "population": "ok" if player_check_flags["population"] else "error",
        "entities": ("ok" if player_check_flags["entities"] else "error") if trace_ok else "unavailable",
        "carriers": ("ok" if player_check_flags["carriers"] else "error") if trace_ok else ("partial" if player_check_flags["carriers"] else "error"),
        "queues": ("ok" if player_check_flags["queues"] else "error") if trace_ok else "unavailable",
        "damage": ("ok" if player_check_flags["damage"] else "error") if trace_ok else "unavailable",
    }

    winning_sides = [sk for sk, row in teams_out.items() if row["winner"]]
    return {
        "schema": SCHEMA,
        "match": {
            "tick": world.tick,
            "time": _num(world.time),
            "hz": world.hz,
            "seed": world.seed,
            "victory": world.victory,
            "status": outcome["status"],
            "winners": winners,
            "winning_sides": winning_sides,
            "defeated": [pid for pid in player_ids if world.players[pid].defeated],
            "surviving": [pid for pid in player_ids if not world.players[pid].defeated],
            "rules": {
                "label": world.rules.label,
                "fingerprint": world.rules.fingerprint,
            },
        },
        "trace": trace_info,
        "reconciliation": {
            "ok": trace_ok and not errors,
            "state_ok": not errors,
            "checks": checks,
            "errors": errors,
        },
        "unknowns": unknowns,
        "unknown_source_damage": _fin_dmg(replayed["unknown_source_dmg"]) if trace_ok else None,
        "players": players_out,
        "teams": teams_out,
    }
