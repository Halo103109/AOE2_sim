"""Read-only post-match timeout attribution and survival-condition audit.

Inspects a finished ``World`` using its active victory / ``Endgame`` settings
to explain why each seat or side is still active or defeated, which entities
count as alive, whether each seat can still produce units from its existing
producers, queues, stock and population cap, and whether sides are still
engaging in combat. Never mutates ``World`` or alters match rules/outcomes,
and never infers a winner from timeout or zero population.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import json
from math import floor, isfinite
from pathlib import Path

from . import output as cli_output
from .combat import armed, can_fire
from .dropoff import adjacent_berths
from .endgame import DEFAULTS as ENDGAME_DEFAULTS, Endgame, side_label
from .rules import RESOURCES, prerequisites, producers
from .world import World

SCHEMA = "sim.timeout_report.v1"
DEFAULT_RECENT_S = 60.0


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


def _res_map(vec) -> dict[str, int]:
    return {
        "food": int(vec[0]),
        "wood": int(vec[1]),
        "gold": int(vec[2]),
        "stone": int(vec[3]),
        "total": int(sum(vec)),
    }


def _resolve_endgame(world: World, endgame: Endgame | None):
    attached = world.systems.endgame if world.systems is not None else None
    if endgame is not None:
        if not isinstance(endgame, Endgame):
            raise TypeError("expected Endgame or None")
        if attached is not None and endgame is not attached:
            raise ValueError("world already has a different attached Endgame")
        expected_roster = [[k, side_label(p.slot)] for k, p in world.players.items()]
        if endgame.roster is not None and endgame.roster != expected_roster:
            raise ValueError("endgame state belongs to a different roster")
        return endgame, "explicit_endgame"
    if attached is not None:
        return attached, "systems.endgame"
    return None, "world.victory"


def _effective_rules(world: World, endgame: Endgame | None, source: str) -> dict:
    cfg = deepcopy(endgame.config) if endgame is not None else deepcopy(ENDGAME_DEFAULTS)
    mode = endgame.mode(world) if endgame is not None else world.victory
    makers: set[str] = set()
    recovery: set[str] = set()
    for spec in world.rules.types.values():
        sites = {spec.producer} | set(getattr(spec, "producers", None) or ())
        sites.discard("")
        makers |= sites
        if spec.gathers:
            recovery |= sites
    limit_s = cfg["time"]["limit_s"]
    limit_ticks = world.limit if limit_s is None else world.ticks(limit_s)
    return {
        "source": source,
        "victory_mode": mode,
        "elimination_enabled": mode != "sandbox",
        "await_shots": bool(cfg["await_shots"]) if endgame is not None else True,
        "credit": cfg["credit"],
        "eliminated_cleanup": cfg["eliminated"],
        "time_limit_ticks": limit_ticks,
        "time_limit_s": _num(limit_ticks / world.hz),
        "time_tiebreak": cfg["time"]["tiebreak"],
        "alive_config": deepcopy(cfg["alive"]),
        "wonder_enabled": cfg["wonder"] is not None,
        "objectives_enabled": getattr(world, "objectives", None) is not None,
        "producer_kinds": sorted(makers),
        "economy_producer_kinds": sorted(recovery),
        "_makers": frozenset(makers),
        "_recovery": frozenset(recovery),
    }


def _alive_classification(world: World, unit, mode: str, alive_cfg: dict, makers, recovery):
    """Pure read-only mirror of Endgame._alive / World._settle."""
    if mode == "sandbox":
        return False, None, []
    spec = world.spec(unit)
    if mode == "last_standing":
        if not spec.footprint:
            bucket = "garrisoned" if unit.inside else "mobile_outside"
        elif unit.builders_needed:
            bucket = "foundations"
        else:
            bucket = "completed_buildings"
        return True, bucket, ["any_entity"]

    # mode == "conquest"
    if not spec.footprint:
        if unit.inside and not alive_cfg["garrisoned"]:
            return False, None, []
        allowed = alive_cfg["units"]
        if allowed == "all" or spec.group in allowed or unit.kind in allowed:
            if unit.inside:
                return True, "garrisoned", ["garrisoned_unit"]
            return True, "mobile_outside", ["mobile_unit"]
        return False, None, []

    if unit.builders_needed and not alive_cfg["foundations"]:
        return False, None, []
    reasons = []
    if alive_cfg["producers"] and unit.kind in makers:
        reasons.append("producer_building")
    if alive_cfg["economy"] and unit.kind in recovery:
        reasons.append("economy_building")
    if unit.kind in alive_cfg["buildings"]:
        reasons.append("listed_building")
    if not reasons:
        return False, None, []
    if unit.builders_needed:
        reasons.append("foundation")
        return True, "foundations", reasons
    return True, "completed_buildings", reasons


def _occupied_cells(world: World) -> set[tuple[int, int]]:
    return {
        (floor(v.x), floor(v.y))
        for v in world.units.values()
        if not v.inside and not world.spec(v).footprint
    }


def _can_spawn_from(world: World, building, item_spec, occupied) -> bool:
    host_spec = world.spec(building)
    p = world.players[building.owner]
    cells = world.grid.around(
        building.pos,
        2.5 + host_spec.footprint / 2,
        item_spec.medium,
        occupied,
        p.slot.facing or 1,
    )
    if host_spec.medium == "water" and host_spec.footprint and item_spec.medium == "water":
        berths = adjacent_berths(world.grid, building, host_spec, item_spec.medium)
        cells = [pt for pt in cells if (floor(pt[0]), floor(pt[1])) in berths]
    return bool(cells)


def _check_trace(world: World) -> dict:
    counted_total = sum(world.counts.values())
    event_count = len(world.events)
    if not world.trace:
        return {
            "enabled": False,
            "complete": False,
            "reason": "trace_disabled",
            "event_count": event_count,
            "counted_events": counted_total,
        }
    if event_count != counted_total:
        return {
            "enabled": True,
            "complete": False,
            "reason": "events_incomplete",
            "event_count": event_count,
            "counted_events": counted_total,
        }
    observed = Counter()
    for ev in world.events:
        if not isinstance(ev, dict) or not isinstance(ev.get("event"), str):
            return {
                "enabled": True,
                "complete": False,
                "reason": "malformed_events",
                "event_count": event_count,
                "counted_events": counted_total,
            }
        observed[ev["event"]] += 1
    expected = Counter({k: v for k, v in world.counts.items() if v})
    if observed != expected:
        return {
            "enabled": True,
            "complete": False,
            "reason": "events_count_mismatch",
            "event_count": event_count,
            "counted_events": counted_total,
        }
    return {
        "enabled": True,
        "complete": True,
        "reason": None,
        "event_count": event_count,
        "counted_events": counted_total,
    }


def _spec_for(world: World, owner: int | None, kind: str | None):
    if not kind:
        return None
    if owner in world.players and kind in world.players[owner].types:
        return world.players[owner].types[kind]
    return world.rules.types.get(kind)


def _pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


def _reciprocal_pairs(edges: set[tuple[str, str]]) -> list[list[str]]:
    return sorted([a, b] for a, b in edges if a < b and (b, a) in edges)


def _has_directed_cycle(edges: set[tuple[str, str]]) -> bool:
    adj: dict[str, list[str]] = {}
    for src, dst in edges:
        if src == dst:
            return True
        adj.setdefault(src, []).append(dst)
    state: dict[str, int] = {}

    def dfs(node: str) -> bool:
        state[node] = 1
        for nxt in adj.get(node, ()):
            st = state.get(nxt, 0)
            if st == 1 or (st == 0 and dfs(nxt)):
                return True
        state[node] = 2
        return False

    return any(state.get(node, 0) == 0 and dfs(node) for node in adj)


def _replay_trace(world: World, recent_start: int, side_by_seat: dict[int, str]):
    """Replay complete World.events to gather defeat ticks, mobile-unit timeline, and recent combat."""
    actor_owner: dict[int, int] = {u.id: u.owner for u in world.units.values()}
    actor_is_mobile: dict[int, bool] = {}
    live_mobile: dict[int, set[int]] = {k: set() for k in world.players}
    no_mobile_since: dict[int, int | None] = {k: 0 for k in world.players}
    last_mobile_lost_tick: dict[int, int | None] = {k: None for k in world.players}
    mobile_reconstruct_ok = True

    active_pacts: set[tuple[int, int]] = set()
    pending_hostile_shots: Counter[tuple[int, int, int]] = Counter()
    hostile_damage_hits: set[tuple[int, int, int]] = set()

    def allied_then(a: int, b: int) -> bool:
        return side_by_seat.get(a) == side_by_seat.get(b) or _pair(a, b) in active_pacts

    defeats_from_trace: dict[int, dict] = {}
    last_ticks = {
        "fire": None,
        "damage": None,
        "death": None,
        "hostile_combat": None,
        "hostile_effective_damage": None,
        "trained": None,
        "constructed": None,
        "delivery": None,
        "defeated": None,
    }
    recent = {
        "window_start_tick": recent_start,
        "window_end_tick": world.tick,
        "fire": 0,
        "miss": 0,
        "damage": 0,
        "damage_actual": 0.0,
        "death": 0,
        "hostile_fire": 0,
        "hostile_miss": 0,
        "hostile_damage": 0,
        "hostile_effective_damage": 0,
        "hostile_zero_damage": 0,
        "hostile_damage_actual": 0.0,
        "hostile_deaths": 0,
        "trained": 0,
        "constructed": 0,
        "delivery": 0,
        "fire_edges": set(),
        "damage_edges": set(),
        "unattributed_combat_events": 0,
        "per_seat_damage_dealt": Counter(),
        "per_seat_damage_taken": Counter(),
        "per_seat_fires": Counter(),
        "per_seat_deaths": Counter(),
    }

    for ev in world.events:
        kind = ev["event"]
        tick = ev.get("tick")
        actor = ev.get("actor")
        in_recent = isinstance(tick, int) and recent_start <= tick <= world.tick

        if kind == "spawn":
            owner = ev.get("owner")
            kname = ev.get("kind_name")
            if isinstance(actor, int) and owner in world.players:
                actor_owner[actor] = owner
                spec = _spec_for(world, owner, kname)
                if spec is None:
                    mobile_reconstruct_ok = False
                elif not spec.footprint:
                    actor_is_mobile[actor] = True
                    live_mobile[owner].add(actor)
                    no_mobile_since[owner] = None
                else:
                    actor_is_mobile[actor] = False
        elif kind == "pact_began":
            owner = ev.get("owner")
            peer = ev.get("peer")
            if isinstance(owner, int) and isinstance(peer, int):
                active_pacts.add(_pair(owner, peer))
        elif kind == "pact_ended":
            owner = ev.get("owner")
            peer = ev.get("peer")
            if isinstance(owner, int) and isinstance(peer, int):
                active_pacts.discard(_pair(owner, peer))
        elif kind == "defeated":
            owner = ev.get("owner")
            if owner in world.players and owner not in defeats_from_trace:
                defeats_from_trace[owner] = {
                    "tick": tick if isinstance(tick, int) else None,
                    "cause": ev.get("reason") or "eliminated",
                }
            if isinstance(tick, int):
                last_ticks["defeated"] = tick
        elif kind == "trained":
            if isinstance(tick, int):
                last_ticks["trained"] = tick
            if in_recent:
                recent["trained"] += 1
        elif kind == "constructed":
            if isinstance(tick, int):
                last_ticks["constructed"] = tick
            if in_recent:
                recent["constructed"] += 1
        elif kind == "delivery":
            if isinstance(tick, int):
                last_ticks["delivery"] = tick
            if in_recent:
                recent["delivery"] += 1
        elif kind == "fire":
            if isinstance(tick, int):
                last_ticks["fire"] = tick
            attacker = actor_owner.get(actor)
            target = ev.get("target")
            victim = actor_owner.get(target)
            a_side = side_by_seat.get(attacker) if attacker is not None else None
            v_side = side_by_seat.get(victim) if victim is not None else None
            hostile = (
                attacker is not None
                and victim is not None
                and a_side is not None
                and v_side is not None
                and not allied_then(attacker, victim)
            )
            if hostile:
                if isinstance(tick, int):
                    last_ticks["hostile_combat"] = tick
                impact = ev.get("impact")
                shots = int(ev.get("shots", 1) or 1)
                if isinstance(actor, int) and isinstance(target, int) and isinstance(impact, int):
                    pending_hostile_shots[(actor, target, impact)] += max(1, shots)
            if in_recent:
                recent["fire"] += 1
                if attacker is not None:
                    recent["per_seat_fires"][attacker] += 1
                if hostile:
                    recent["hostile_fire"] += 1
                    recent["fire_edges"].add((a_side, v_side))
                elif a_side is None or v_side is None:
                    recent["unattributed_combat_events"] += 1
        elif kind == "miss":
            attacker = actor_owner.get(actor)
            target = ev.get("target")
            victim = actor_owner.get(target)
            a_side = side_by_seat.get(attacker) if attacker is not None else None
            v_side = side_by_seat.get(victim) if victim is not None else None
            shot_key = (
                (actor, target, tick)
                if isinstance(actor, int) and isinstance(target, int) and isinstance(tick, int)
                else None
            )
            was_pending_hostile = bool(shot_key and pending_hostile_shots.get(shot_key, 0) > 0)
            if was_pending_hostile:
                pending_hostile_shots[shot_key] -= 1
            hostile = (
                attacker is not None
                and victim is not None
                and a_side is not None
                and v_side is not None
                and (was_pending_hostile or not allied_then(attacker, victim))
            )
            if in_recent:
                recent["miss"] += 1
                if hostile:
                    recent["hostile_miss"] += 1
                elif a_side is None or v_side is None:
                    recent["unattributed_combat_events"] += 1
        elif kind == "damage":
            if isinstance(tick, int):
                last_ticks["damage"] = tick
            actual = float(ev.get("damage", 0) or 0)
            attacker = actor_owner.get(actor)
            target = ev.get("target")
            victim = actor_owner.get(target)
            a_side = side_by_seat.get(attacker) if attacker is not None else None
            v_side = side_by_seat.get(victim) if victim is not None else None
            shot_key = (
                (actor, target, tick)
                if isinstance(actor, int) and isinstance(target, int) and isinstance(tick, int)
                else None
            )
            was_pending_hostile = bool(shot_key and pending_hostile_shots.get(shot_key, 0) > 0)
            if was_pending_hostile:
                pending_hostile_shots[shot_key] -= 1
            hostile = (
                attacker is not None
                and victim is not None
                and a_side is not None
                and v_side is not None
                and (was_pending_hostile or not allied_then(attacker, victim))
            )
            if hostile and isinstance(tick, int):
                last_ticks["hostile_combat"] = tick
                if actual > 0:
                    last_ticks["hostile_effective_damage"] = tick
                    if isinstance(actor, int) and isinstance(target, int):
                        hostile_damage_hits.add((actor, target, tick))
            if in_recent:
                recent["damage"] += 1
                recent["damage_actual"] += actual
                if attacker is not None:
                    recent["per_seat_damage_dealt"][attacker] += actual
                if victim is not None:
                    recent["per_seat_damage_taken"][victim] += actual
                if hostile:
                    recent["hostile_damage"] += 1
                    recent["hostile_damage_actual"] += actual
                    if actual > 0:
                        recent["hostile_effective_damage"] += 1
                        recent["damage_edges"].add((a_side, v_side))
                    else:
                        recent["hostile_zero_damage"] += 1
                elif a_side is None or v_side is None:
                    recent["unattributed_combat_events"] += 1
        elif kind in ("death", "removed"):
            owner = ev.get("owner")
            if owner is None and isinstance(actor, int):
                owner = actor_owner.get(actor)
            if isinstance(actor, int) and owner in live_mobile and actor in live_mobile[owner]:
                live_mobile[owner].remove(actor)
                if isinstance(tick, int):
                    last_mobile_lost_tick[owner] = tick
                    if not live_mobile[owner]:
                        no_mobile_since[owner] = tick
            if kind == "death":
                if isinstance(tick, int):
                    last_ticks["death"] = tick
                source = ev.get("source")
                reason = ev.get("reason", "combat")
                attacker = actor_owner.get(source) if isinstance(source, int) and source else None
                a_side = side_by_seat.get(attacker) if attacker is not None else None
                v_side = side_by_seat.get(owner) if owner is not None else None
                combat_death = reason in ("combat", "carrier_lost")
                matched_hit = (
                    isinstance(source, int)
                    and isinstance(actor, int)
                    and isinstance(tick, int)
                    and (source, actor, tick) in hostile_damage_hits
                )
                hostile = (
                    combat_death
                    and attacker is not None
                    and owner is not None
                    and a_side is not None
                    and v_side is not None
                    and (matched_hit or not allied_then(attacker, owner))
                )
                if hostile and isinstance(tick, int):
                    last_ticks["hostile_combat"] = tick
                    last_ticks["hostile_effective_damage"] = tick
                if in_recent:
                    recent["death"] += 1
                    if owner is not None:
                        recent["per_seat_deaths"][owner] += 1
                    if hostile:
                        recent["hostile_deaths"] += 1
                        recent["damage_edges"].add((a_side, v_side))
                    elif combat_death and (a_side is None or v_side is None):
                        recent["unattributed_combat_events"] += 1

    # Self-verify reconstructed live mobile units against world.units
    for k in world.players:
        actual_mobile = {
            u.id for u in world.units.values() if u.owner == k and not world.spec(u).footprint
        }
        if live_mobile[k] != actual_mobile:
            mobile_reconstruct_ok = False
            break

    relations = world.systems.relations if world.systems is not None else None
    diplomacy_timeline_ok = True
    if relations is not None:
        actual_pacts = {_pair(a, b) for a, b in relations._pacts}
        if active_pacts != actual_pacts:
            diplomacy_timeline_ok = False

    return {
        "defeats": defeats_from_trace,
        "last_ticks": last_ticks,
        "recent": recent,
        "mobile_timeline_ok": mobile_reconstruct_ok,
        "diplomacy_timeline_ok": diplomacy_timeline_ok,
        "no_mobile_since": no_mobile_since,
        "last_mobile_lost_tick": last_mobile_lost_tick,
    }


def _evaluate_production(world: World, seat: int, own_units: list, occupied) -> dict:
    p = world.players[seat]
    completed_buildings = [u for u in own_units if world.spec(u).footprint and not u.builders_needed]
    complete_kinds = {u.kind for u in completed_buildings}
    completed_by_kind = Counter(u.kind for u in completed_buildings)
    free_slot_buildings = [b for b in completed_buildings if len(b.queue) < 5]
    free_slot_kinds = {b.kind for b in free_slot_buildings}

    queued_units = []
    queued_techs = []
    queue_pop_blocked = 0
    queue_spawn_blocked = 0
    queue_head_blocked = 0
    unblocked_queued_units = 0
    unblocked_queued_techs = 0
    ticks_to_next_unit = None
    building_head_blocked: dict[int, bool] = {}
    building_projected_pop: dict[int, int] = {}

    for b in sorted(completed_buildings, key=lambda u: u.id):
        cum_ticks = 0
        head_blocked = False
        projected_pop = p.pop
        first_deliverable_seen = False
        for job in b.queue:
            step_ticks = job.ticks if job.ticks > 0 else 1
            if job.item in world.rules.techs:
                blocked_by_head = head_blocked
                if not blocked_by_head:
                    cum_ticks += step_ticks
                    unblocked_queued_techs += 1
                queued_techs.append({
                    "building_id": b.id,
                    "building_kind": b.kind,
                    "item": job.item,
                    "ticks_remaining": job.ticks,
                    "blocked_by_head": blocked_by_head,
                })
            else:
                resolved = p.aliases.get(job.item, job.item)
                item_spec = p.types[resolved]
                blocked_by_head = head_blocked
                # Align with economy.produce(): `if p.pop + item.pop > p.limit: continue`
                # even when item.pop == 0 if existing pop already exceeds limit.
                pop_blocked = projected_pop + item_spec.pop > p.limit
                spawn_blocked = not _can_spawn_from(world, b, item_spec, occupied)
                deliverable = not blocked_by_head and not pop_blocked and not spawn_blocked
                if pop_blocked:
                    queue_pop_blocked += 1
                if spawn_blocked:
                    queue_spawn_blocked += 1
                if blocked_by_head:
                    queue_head_blocked += 1
                if deliverable:
                    cum_ticks += step_ticks
                    projected_pop += item_spec.pop
                    unblocked_queued_units += 1
                    eta_ticks = cum_ticks
                    if not first_deliverable_seen:
                        first_deliverable_seen = True
                        if ticks_to_next_unit is None or cum_ticks < ticks_to_next_unit:
                            ticks_to_next_unit = cum_ticks
                else:
                    head_blocked = True
                    eta_ticks = None
                queued_units.append({
                    "building_id": b.id,
                    "building_kind": b.kind,
                    "item": resolved,
                    "ticks_remaining": job.ticks,
                    "pop": job.pop,
                    "pop_blocked": pop_blocked,
                    "spawn_blocked": spawn_blocked,
                    "blocked_by_head": blocked_by_head,
                    "deliverable": deliverable,
                    "eta_ticks": eta_ticks,
                })
        building_head_blocked[b.id] = head_blocked
        building_projected_pop[b.id] = projected_pop

    # Determine which buildings are capable of producing any unit type in this seat's ruleset
    seat_unit_makers = set()
    for spec in p.types.values():
        if not spec.footprint:
            seat_unit_makers.update(producers(spec, p.aliases))
    completed_producer_buildings = [b for b in completed_buildings if b.kind in seat_unit_makers]
    completed_producers_with_slot = [b for b in completed_producer_buildings if len(b.queue) < 5]

    trainable_candidates = []
    queueable_units = []
    queueable_workers = []
    deliverable_units = []
    deliverable_workers = []
    blocked_by_stock = []
    blocked_by_pop = []
    blocked_by_queue_full = []
    new_delivery_reasons: set[str] = set()
    cheapest_shortfall = None

    if not p.defeated:
        known = complete_kinds | set(p.techs)
        for name in sorted(p.types):
            spec = p.types[name]
            if spec.footprint:
                continue
            if p.aliases.get(name, name) != name or name in p.disabled:
                continue
            sites = producers(spec, p.aliases)
            if not any(site in completed_by_kind for site in sites):
                continue
            if spec.age > p.age or not prerequisites(spec, known, p.aliases):
                continue
            trainable_candidates.append(name)
            has_slot = any(site in free_slot_kinds for site in sites)
            # Align queueing strictly with economy._queue(): `if pop and p.pop + p.reserved + pop > p.limit`
            pop_ok = (spec.pop == 0) or (p.pop + p.reserved + spec.pop <= p.limit)
            stock_ok = all(p.stock[i] >= spec.cost[i] for i in range(len(RESOURCES)))
            if has_slot and pop_ok and stock_ok:
                queueable_units.append(name)
                if spec.gathers:
                    queueable_workers.append(name)
                candidate_buildings = [b for b in free_slot_buildings if b.kind in sites]
                can_deliver_name = False
                reasons_for_name: set[str] = set()
                for b in candidate_buildings:
                    b_head = building_head_blocked[b.id]
                    b_pop = building_projected_pop[b.id] + spec.pop > p.limit
                    b_spawn = not _can_spawn_from(world, b, spec, occupied)
                    if not b_head and not b_pop and not b_spawn:
                        can_deliver_name = True
                        break
                    if b_pop:
                        reasons_for_name.add("population_cap")
                    if b_spawn:
                        reasons_for_name.add("spawn_blocked")
                    if b_head:
                        reasons_for_name.add("queue_head_blocked")
                if can_deliver_name:
                    deliverable_units.append(name)
                    if spec.gathers:
                        deliverable_workers.append(name)
                else:
                    new_delivery_reasons |= reasons_for_name
            else:
                if not has_slot:
                    blocked_by_queue_full.append(name)
                if not pop_ok:
                    blocked_by_pop.append(name)
                if not stock_ok:
                    blocked_by_stock.append(name)
                    deficit = tuple(max(0, spec.cost[i] - p.stock[i]) for i in range(len(RESOURCES)))
                    key = (sum(deficit), name)
                    if cheapest_shortfall is None or key < cheapest_shortfall[0]:
                        cheapest_shortfall = (key, name, spec.cost, deficit)

    blockers = []
    if p.defeated:
        blockers.append("defeated")
    elif not queueable_units:
        if not completed_producer_buildings:
            blockers.append("no_completed_producer")
        elif not trainable_candidates:
            blockers.append("all_units_locked")
        else:
            if len(blocked_by_queue_full) == len(trainable_candidates):
                blockers.append("queue_full")
            if len(blocked_by_pop) == len(trainable_candidates):
                blockers.append("population_cap")
            if len(blocked_by_stock) == len(trainable_candidates):
                blockers.append("insufficient_stock")
            if not blockers:
                # Every candidate failed a different combination of constraints.
                if blocked_by_pop:
                    blockers.append("population_cap")
                if blocked_by_stock:
                    blockers.append("insufficient_stock")
                if blocked_by_queue_full:
                    blockers.append("queue_full")

    can_queue_any = bool(queueable_units)
    can_queue_worker = bool(queueable_workers)
    can_deliver_queued = unblocked_queued_units > 0
    can_deliver_new = bool(deliverable_units)
    can_deliver_any = bool(not p.defeated and (can_deliver_new or can_deliver_queued))
    can_deliver_worker = bool(
        not p.defeated
        and (
            deliverable_workers
            or any(j["deliverable"] and p.types[j["item"]].gathers for j in queued_units)
        )
    )
    can_continue = can_deliver_any

    delivery_blockers: list[str] = []
    if p.defeated:
        delivery_blockers.append("defeated")
    elif not can_deliver_any:
        reason_pool: set[str] = set()
        if queued_units:
            if queue_pop_blocked:
                reason_pool.add("population_cap")
            if queue_spawn_blocked:
                reason_pool.add("spawn_blocked")
            if queue_head_blocked:
                reason_pool.add("queue_head_blocked")
        if can_queue_any:
            reason_pool |= new_delivery_reasons
        elif not reason_pool:
            reason_pool.update(blockers)
        order = (
            "no_completed_producer",
            "all_units_locked",
            "population_cap",
            "spawn_blocked",
            "queue_head_blocked",
            "insufficient_stock",
            "queue_full",
        )
        delivery_blockers = [r for r in order if r in reason_pool]

    exchange = world.systems.exchange if world.systems is not None else None
    market_info = {"enabled": exchange is not None, "has_market": False,
                   "can_sell_lot": False, "can_buy_lot": False}
    if exchange is not None and not p.defeated:
        market_kind = exchange.config.get("market")
        has_market = bool(market_kind and market_kind in complete_kinds)
        market_info["has_market"] = has_market
        if has_market:
            lot = exchange.config["lot"]
            quotes = exchange.quotes()
            gold = p.stock[RESOURCES.index("gold")]
            market_info["can_sell_lot"] = any(
                p.stock[RESOURCES.index(q.item)] >= lot for q in quotes
            )
            market_info["can_buy_lot"] = any(gold >= q.buy for q in quotes)

    return {
        "pop": p.pop,
        "reserved_pop": p.reserved,
        "pop_limit": p.limit,
        "pop_cap": p.slot.cap,
        "housing": p.housing,
        "extra_housing": p.extra_housing,
        "pop_headroom": p.limit - p.pop - p.reserved,
        "stock": _res_map(p.stock),
        "age": p.age,
        "completed_producers": len(completed_producer_buildings),
        "completed_producers_by_kind": dict(sorted(Counter(b.kind for b in completed_producer_buildings).items())),
        "completed_producers_with_free_slot": len(completed_producers_with_slot),
        "queued_unit_count": len(queued_units),
        "queued_tech_count": len(queued_techs),
        "queued_units_unblocked": unblocked_queued_units,
        "queued_units_pop_blocked": queue_pop_blocked,
        "queued_units_spawn_blocked": queue_spawn_blocked,
        "queued_units_head_blocked": queue_head_blocked,
        "queued_techs_unblocked": unblocked_queued_techs,
        "ticks_to_next_queued_unit": ticks_to_next_unit,
        "queued_units": queued_units,
        "queued_techs": queued_techs,
        "trainable_candidates": trainable_candidates,
        "queueable_units_now": queueable_units,
        "queueable_workers_now": queueable_workers,
        "deliverable_units_now": deliverable_units,
        "deliverable_workers_now": deliverable_workers,
        "can_queue_any_unit": can_queue_any,
        "can_queue_worker": can_queue_worker,
        "can_deliver_queued_unit": can_deliver_queued,
        "can_deliver_new_unit": can_deliver_new,
        "can_deliver_any_unit": can_deliver_any,
        "can_deliver_worker": can_deliver_worker,
        "can_continue_producing": can_continue,
        "blockers": blockers,
        "delivery_blockers": delivery_blockers,
        "closest_unaffordable_unit": (
            None
            if cheapest_shortfall is None or "insufficient_stock" not in blockers
            else {
                "unit": cheapest_shortfall[1],
                "cost": _res_map(cheapest_shortfall[2]),
                "deficit": _res_map(cheapest_shortfall[3]),
            }
        ),
        "market_exchange": market_info,
    }


def _evaluate_end_state_combat(world: World, side_by_seat: dict[int, str], active_sides: set[str]):
    shots_by_side = Counter()
    shots_targeting_side = Counter()
    shots_between_active_sides = 0
    shot_edges_in_flight: set[tuple[str, str]] = set()
    for s in world.shots:
        s_side = side_by_seat.get(s.owner)
        if s_side:
            shots_by_side[s_side] += 1
        target = world.units.get(s.target)
        t_side = side_by_seat.get(target.owner) if target is not None else None
        if t_side:
            shots_targeting_side[t_side] += 1
        if s_side in active_sides and t_side in active_sides and s_side != t_side:
            shots_between_active_sides += 1
            shot_edges_in_flight.add((s_side, t_side))

    active_outside = [
        u for u in world.units.values()
        if not u.inside and not world.players[u.owner].defeated
    ]
    attack_orders_total = 0
    attack_orders_live_enemy = 0
    assault_orders = 0
    in_firing_range = 0
    attack_intent_edges: set[tuple[str, str]] = set()
    per_seat_orders = {k: Counter() for k in world.players}
    per_seat_idle_workers = Counter()
    per_seat_idle_non_workers = Counter()
    per_seat_blocked_mobile = Counter()

    for u in active_outside:
        spec = world.spec(u)
        verb = u.order.verb
        if not spec.footprint:
            per_seat_orders[u.owner][verb] += 1
            if verb == "idle":
                if spec.gathers:
                    per_seat_idle_workers[u.owner] += 1
                else:
                    per_seat_idle_non_workers[u.owner] += 1
            if u.blocked > 0:
                per_seat_blocked_mobile[u.owner] += 1
        if verb == "attack":
            attack_orders_total += 1
            target = world.units.get(u.order.target)
            if (target is not None and not target.inside
                    and not world.allied(u.owner, target.owner)):
                attack_orders_live_enemy += 1
                a_side = side_by_seat[u.owner]
                t_side = side_by_seat[target.owner]
                if a_side in active_sides and t_side in active_sides and a_side != t_side:
                    attack_intent_edges.add((a_side, t_side))
        elif verb == "assault":
            assault_orders += 1

    # Pure read-only range check for active combat-ordered armed entities (intent/posture only, not fired)
    combat_verbs = ("attack", "assault", "guard")
    armed_outside = [
        u for u in active_outside
        if u.order.verb in combat_verbs and armed(u, world.spec(u))
    ]
    for u in armed_outside:
        spec_u = world.spec(u)
        u_side = side_by_seat[u.owner]
        hit_any = False
        for v in active_outside:
            if v.owner == u.owner or world.allied(u.owner, v.owner):
                continue
            if u.order.verb == "attack" and u.order.target != v.id:
                continue
            spec_v = world.spec(v)
            if can_fire(u, v, spec_u, spec_v):
                hit_any = True
                v_side = side_by_seat[v.owner]
                if u_side in active_sides and v_side in active_sides and u_side != v_side:
                    attack_intent_edges.add((u_side, v_side))
        if hit_any:
            in_firing_range += 1

    return {
        "shots_in_flight": len(world.shots),
        "shots_between_active_sides": shots_between_active_sides,
        "shots_by_side": dict(sorted(shots_by_side.items())),
        "shots_targeting_side": dict(sorted(shots_targeting_side.items())),
        "shot_edges_in_flight": sorted([a, b] for a, b in shot_edges_in_flight),
        "attack_orders_total": attack_orders_total,
        "attack_orders_live_enemy": attack_orders_live_enemy,
        "assault_orders": assault_orders,
        "armed_units_in_firing_range": in_firing_range,
        "attack_intent_edges": sorted([a, b] for a, b in attack_intent_edges),
        "attack_intent_sides": sorted({a for a, _ in attack_intent_edges}),
        "targeted_intent_sides": sorted({b for _, b in attack_intent_edges}),
        "_per_seat_orders": per_seat_orders,
        "_per_seat_idle_workers": per_seat_idle_workers,
        "_per_seat_idle_non_workers": per_seat_idle_non_workers,
        "_per_seat_blocked_mobile": per_seat_blocked_mobile,
    }


def summarize(world: World, *, endgame: Endgame | None = None, recent_s: float = DEFAULT_RECENT_S) -> dict:
    """Return a read-only, JSON-serializable post-match timeout and survival audit."""
    if not isinstance(world, World):
        raise TypeError("expected a World")
    if world.outcome is None:
        raise ValueError("world has not finished yet")
    if type(recent_s) not in (int, float) or not isfinite(recent_s) or recent_s <= 0:
        raise ValueError("recent_s must be a positive finite number")

    eg, source = _resolve_endgame(world, endgame)
    rules_info = _effective_rules(world, eg, source)
    mode = rules_info["victory_mode"]
    alive_cfg = rules_info["alive_config"]
    makers = rules_info["_makers"]
    recovery = rules_info["_recovery"]
    elimination_enabled = rules_info["elimination_enabled"]

    trace_info = _check_trace(world)
    unknowns: list[dict] = []

    side_by_seat = {k: side_label(p.slot) for k, p in world.players.items()}
    recent_ticks = max(1, world.ticks(recent_s))
    recent_start = max(0, world.tick - recent_ticks + 1)

    trace_data = (
        _replay_trace(world, recent_start, side_by_seat)
        if trace_info["complete"]
        else None
    )

    occupied = _occupied_cells(world)
    active_seats_all = [k for k, p in sorted(world.players.items()) if not p.defeated]
    active_sides_set = {side_by_seat[k] for k in active_seats_all}

    end_combat = _evaluate_end_state_combat(world, side_by_seat, active_sides_set)
    per_seat_orders = end_combat.pop("_per_seat_orders")
    per_seat_idle_workers = end_combat.pop("_per_seat_idle_workers")
    per_seat_idle_non_workers = end_combat.pop("_per_seat_idle_non_workers")
    per_seat_blocked_mobile = end_combat.pop("_per_seat_blocked_mobile")

    # Per-seat analysis
    players_out = {}
    side_seats: dict[str, list[int]] = {}
    for seat in sorted(world.players):
        p = world.players[seat]
        slabel = side_by_seat[seat]
        side_seats.setdefault(slabel, []).append(seat)
        own = sorted((u for u in world.units.values() if u.owner == seat), key=lambda u: u.id)

        by_kind = Counter()
        buildings_by_kind: dict[str, dict] = {}
        mobile_outside = 0
        garrisoned = 0
        workers_outside = 0
        workers_garrisoned = 0
        armed_mobile = 0
        other_mobile = 0
        buildings_completed = 0
        foundations = 0
        renewing_fields = 0
        producer_buildings_completed = 0
        producer_buildings_foundations = 0
        economy_buildings_completed = 0
        economy_buildings_foundations = 0
        hp_total = 0.0
        building_hp_total = 0.0
        producer_building_hp_total = 0.0
        cargo_vec = [0, 0, 0, 0]
        garrison_hosts: dict[int, list[dict]] = {}

        alive_count = 0
        alive_by_kind = Counter()
        alive_buckets = Counter({
            "mobile_outside": 0,
            "garrisoned": 0,
            "completed_buildings": 0,
            "foundations": 0,
        })
        alive_by_reason = Counter()
        alive_units = []

        for u in own:
            spec = world.spec(u)
            by_kind[u.kind] += 1
            hp_total += u.hp
            if u.cargo and u.cargo_kind in RESOURCES:
                cargo_vec[RESOURCES.index(u.cargo_kind)] += u.cargo
            if not spec.footprint:
                if u.inside:
                    garrisoned += 1
                    garrison_hosts.setdefault(u.inside, []).append({"id": u.id, "kind": u.kind})
                    if spec.gathers:
                        workers_garrisoned += 1
                else:
                    mobile_outside += 1
                    if spec.gathers:
                        workers_outside += 1
                if not spec.gathers:
                    if spec.attack > 0:
                        armed_mobile += 1
                    else:
                        other_mobile += 1
            else:
                building_hp_total += u.hp
                row = buildings_by_kind.setdefault(
                    u.kind,
                    {"completed": 0, "foundations": 0, "renewing": 0, "hp": 0.0, "max_hp": 0.0},
                )
                row["hp"] += u.hp
                row["max_hp"] += spec.hp
                if u.builders_needed:
                    if u.renewing:
                        renewing_fields += 1
                        row["renewing"] += 1
                    else:
                        foundations += 1
                        row["foundations"] += 1
                    if u.kind in makers:
                        producer_buildings_foundations += 1
                    if u.kind in recovery:
                        economy_buildings_foundations += 1
                else:
                    buildings_completed += 1
                    row["completed"] += 1
                    if u.kind in makers:
                        producer_buildings_completed += 1
                        producer_building_hp_total += u.hp
                    if u.kind in recovery:
                        economy_buildings_completed += 1

            if elimination_enabled:
                is_alive, bucket, reasons = _alive_classification(
                    world, u, mode, alive_cfg, makers, recovery
                )
                if is_alive:
                    alive_count += 1
                    alive_by_kind[u.kind] += 1
                    alive_buckets[bucket] += 1
                    for r in reasons:
                        alive_by_reason[r] += 1
                    alive_units.append((u, bucket, reasons))

        for row in buildings_by_kind.values():
            row["hp"] = _num(row["hp"])
            row["max_hp"] = _num(row["max_hp"])

        garrison_summary = []
        for host_id, passengers in sorted(garrison_hosts.items()):
            host = world.units.get(host_id)
            garrison_summary.append({
                "host_id": host_id,
                "host_kind": host.kind if host is not None else None,
                "host_is_transport": bool(host is not None and world.spec(host).transport),
                "passenger_count": len(passengers),
                "passengers_by_kind": dict(sorted(Counter(item["kind"] for item in passengers).items())),
            })

        # Defeat status and timing
        defeat_info = eg.defeats.get(seat) if eg is not None else None
        if defeat_info is None and trace_data is not None:
            defeat_info = trace_data["defeats"].get(seat)
        if not p.defeated:
            seat_status = "active"
            defeated_tick = None
            defeated_s = None
            defeated_reason = None
        elif defeat_info is not None:
            seat_status = defeat_info["cause"]
            defeated_tick = defeat_info["tick"]
            defeated_s = _num(defeated_tick / world.hz) if defeated_tick is not None else None
            defeated_reason = defeat_info["cause"]
        else:
            seat_status = "defeated"
            defeated_tick = None
            defeated_s = None
            defeated_reason = "unknown"
            unknowns.append({
                "field": f"players.{seat}.survival.defeated_tick",
                "scope": f"seat:{seat}",
                "reason": trace_info["reason"] or "no_endgame_or_defeat_event",
            })

        mobile_total = mobile_outside + garrisoned
        workers_total = workers_outside + workers_garrisoned

        if elimination_enabled:
            alive_mobile = alive_buckets["mobile_outside"] + alive_buckets["garrisoned"]
            only_buildings = bool(alive_count > 0 and alive_mobile == 0)
            # Physical building-type classification (independent of which survival rule kept them alive).
            only_producer_buildings = bool(
                alive_count > 0
                and alive_mobile == 0
                and alive_buckets["foundations"] == 0
                and all(u.kind in makers for u, _, _ in alive_units)
            )
            only_non_producer_buildings = bool(
                alive_count > 0
                and alive_mobile == 0
                and all(u.kind not in makers for u, _, _ in alive_units)
            )
            # Survival-rule criterion: whether the active victory rule specifically kept the seat alive
            # solely via the producer-building rule (false in last_standing / economy / listed_building).
            kept_alive_by_producer_rule = bool(
                alive_count > 0
                and alive_mobile == 0
                and alive_buckets["foundations"] == 0
                and all("producer_building" in reasons for _, _, reasons in alive_units)
            )
            only_garrisoned = bool(
                alive_count > 0 and alive_buckets["garrisoned"] == alive_count
            )
            only_foundations = bool(
                alive_count > 0 and alive_buckets["foundations"] == alive_count
            )
            survival_out = {
                "applicable": True,
                "defeated": p.defeated,
                "status": seat_status,
                "defeated_tick": defeated_tick,
                "defeated_s": defeated_s,
                "defeated_reason": defeated_reason,
                "alive_entity_count": alive_count,
                "alive_by_kind": dict(sorted(alive_by_kind.items())),
                "alive_buckets": dict(alive_buckets),
                "alive_by_reason": dict(sorted(alive_by_reason.items())),
            }
        else:
            only_buildings = False
            only_producer_buildings = False
            only_non_producer_buildings = False
            kept_alive_by_producer_rule = False
            only_garrisoned = False
            only_foundations = False
            survival_out = {
                "applicable": False,
                "defeated": p.defeated,
                "status": seat_status,
                "defeated_tick": defeated_tick,
                "defeated_s": defeated_s,
                "defeated_reason": defeated_reason,
                "alive_entity_count": None,
                "alive_by_kind": None,
                "alive_buckets": None,
                "alive_by_reason": None,
            }

        production_out = _evaluate_production(world, seat, own, occupied)

        # Timeline for mobile-unit depletion
        seat_total_losses = sum(
            cnt for (owner, _), cnt in world.losses.items() if owner == seat and cnt > 0
        )
        seat_mobile_losses = sum(
            cnt
            for (owner, kind), cnt in world.losses.items()
            if owner == seat
            and cnt > 0
            and ((sp := _spec_for(world, seat, kind)) is None or not sp.footprint)
        )
        if trace_data is not None and trace_data["mobile_timeline_ok"]:
            no_mobile_tick = trace_data["no_mobile_since"][seat] if mobile_total == 0 else None
            no_mobile_duration_s = (
                _num((world.tick - no_mobile_tick) / world.hz)
                if no_mobile_tick is not None
                else None
            )
            last_mob_lost = trace_data["last_mobile_lost_tick"][seat]
            timeline_out = {
                "status": "ok",
                "no_mobile_since_tick": no_mobile_tick,
                "no_mobile_since_s": _num(no_mobile_tick / world.hz) if no_mobile_tick is not None else None,
                "no_mobile_duration_s": no_mobile_duration_s,
                "last_mobile_lost_tick": last_mob_lost,
                "last_mobile_lost_s": _num(last_mob_lost / world.hz) if last_mob_lost is not None else None,
            }
        elif mobile_total > 0:
            if seat_mobile_losses == 0 and world.counts.get("removed", 0) == 0:
                timeline_out = {
                    "status": "ok",
                    "no_mobile_since_tick": None,
                    "no_mobile_since_s": None,
                    "no_mobile_duration_s": None,
                    "last_mobile_lost_tick": None,
                    "last_mobile_lost_s": None,
                }
            else:
                timeline_reason = (
                    "mobile_timeline_reconstruct_mismatch"
                    if trace_data is not None
                    else (trace_info["reason"] or "trace_unavailable")
                )
                timeline_out = {
                    "status": "partial",
                    "reason": timeline_reason,
                    "no_mobile_since_tick": None,
                    "no_mobile_since_s": None,
                    "no_mobile_duration_s": None,
                    "last_mobile_lost_tick": None,
                    "last_mobile_lost_s": None,
                }
                unknowns.append({
                    "field": f"players.{seat}.timeline.last_mobile_lost_tick",
                    "scope": f"seat:{seat}",
                    "reason": timeline_reason,
                })
        elif world.counts.get("death", 0) == 0 and world.counts.get("removed", 0) == 0:
            timeline_out = {
                "status": "ok",
                "no_mobile_since_tick": 0,
                "no_mobile_since_s": 0,
                "no_mobile_duration_s": _num(world.time),
                "last_mobile_lost_tick": None,
                "last_mobile_lost_s": None,
            }
        else:
            timeline_reason = (
                "mobile_timeline_reconstruct_mismatch"
                if trace_data is not None
                else (trace_info["reason"] or "trace_unavailable")
            )
            timeline_out = {
                "status": "unknown",
                "reason": timeline_reason,
                "no_mobile_since_tick": None,
                "no_mobile_since_s": None,
                "no_mobile_duration_s": None,
                "last_mobile_lost_tick": None,
                "last_mobile_lost_s": None,
            }
            if not p.defeated:
                unknowns.append({
                    "field": f"players.{seat}.timeline.no_mobile_since_tick",
                    "scope": f"seat:{seat}",
                    "reason": timeline_reason,
                })

        flags = {
            "zero_pop": p.pop == 0,
            "no_mobile_units": mobile_total == 0,
            "no_workers": workers_total == 0,
            "only_buildings": only_buildings,
            "only_producer_buildings": only_producer_buildings,
            "only_non_producer_buildings": only_non_producer_buildings,
            "kept_alive_by_producer_rule": kept_alive_by_producer_rule,
            "only_garrisoned": only_garrisoned,
            "only_foundations": only_foundations,
            "has_garrisoned_units": garrisoned > 0,
            "has_foundations": foundations > 0,
            "has_renewing_fields": renewing_fields > 0,
            "has_queued_units": production_out["queued_unit_count"] > 0,
            "can_continue_producing": production_out["can_continue_producing"],
            "unable_to_produce_or_gather": (
                not p.defeated and not production_out["can_continue_producing"] and workers_total == 0
            ),
        }

        orders_map = dict(sorted(per_seat_orders[seat].items()))
        active_non_idle_mobile = sum(
            cnt for verb, cnt in orders_map.items() if verb not in ("idle", "guard")
        )
        players_out[str(seat)] = {
            "seat": seat,
            "team": p.slot.team,
            "side": slabel,
            "civ": p.slot.civ,
            "peak_pop": int(world.peak_pop[seat]),
            "survival": survival_out,
            "entities": {
                "total": len(own),
                "mobile_total": mobile_total,
                "mobile_outside": mobile_outside,
                "garrisoned": garrisoned,
                "workers_total": workers_total,
                "workers_outside": workers_outside,
                "workers_garrisoned": workers_garrisoned,
                "armed_mobile": armed_mobile,
                "other_mobile": other_mobile,
                "buildings_total": buildings_completed + foundations + renewing_fields,
                "buildings_completed": buildings_completed,
                "foundations": foundations,
                "renewing_fields": renewing_fields,
                "producer_buildings_completed": producer_buildings_completed,
                "producer_buildings_foundations": producer_buildings_foundations,
                "economy_buildings_completed": economy_buildings_completed,
                "economy_buildings_foundations": economy_buildings_foundations,
                "hp_total": _num(hp_total),
                "building_hp_total": _num(building_hp_total),
                "producer_building_hp_total": _num(producer_building_hp_total),
                "carrying_cargo": _res_map(cargo_vec),
                "by_kind": dict(sorted(by_kind.items())),
                "buildings_by_kind": dict(sorted(buildings_by_kind.items())),
                "garrison_hosts": garrison_summary,
            },
            "production": production_out,
            "activity": {
                "mobile_orders": orders_map,
                "idle_workers": int(per_seat_idle_workers[seat]),
                "idle_non_workers": int(per_seat_idle_non_workers[seat]),
                "blocked_mobile": int(per_seat_blocked_mobile[seat]),
                "active_non_idle_mobile": active_non_idle_mobile,
                "recent_fires": (
                    int(trace_data["recent"]["per_seat_fires"][seat])
                    if trace_data is not None
                    else (0 if world.counts.get("fire", 0) == 0 else None)
                ),
                "recent_damage_dealt": (
                    _num(trace_data["recent"]["per_seat_damage_dealt"][seat])
                    if trace_data is not None
                    else (0 if world.counts.get("damage", 0) == 0 else None)
                ),
                "recent_damage_taken": (
                    _num(trace_data["recent"]["per_seat_damage_taken"][seat])
                    if trace_data is not None
                    else (0 if world.counts.get("damage", 0) == 0 else None)
                ),
                "recent_deaths": (
                    int(trace_data["recent"]["per_seat_deaths"][seat])
                    if trace_data is not None
                    else (0 if world.counts.get("death", 0) == 0 or seat_total_losses == 0 else None)
                ),
            },
            "timeline": timeline_out,
            "flags": flags,
        }

    # Per-side aggregation
    sides_out = {}
    for slabel in sorted(side_seats):
        seats_in_side = side_seats[slabel]
        active_in_side = [k for k in seats_in_side if not world.players[k].defeated]
        defeated_in_side = [k for k in seats_in_side if world.players[k].defeated]
        active_rows = [players_out[str(k)] for k in active_in_side]
        side_alive_count = (
            sum(r["survival"]["alive_entity_count"] for r in active_rows)
            if elimination_enabled
            else None
        )
        side_alive_mobile = (
            sum(
                r["survival"]["alive_buckets"]["mobile_outside"]
                + r["survival"]["alive_buckets"]["garrisoned"]
                for r in active_rows
            )
            if elimination_enabled
            else None
        )
        side_alive_garrisoned = (
            sum(r["survival"]["alive_buckets"]["garrisoned"] for r in active_rows)
            if elimination_enabled
            else None
        )
        side_alive_foundations = (
            sum(r["survival"]["alive_buckets"]["foundations"] for r in active_rows)
            if elimination_enabled
            else None
        )
        total_pop = sum(r["production"]["pop"] for r in active_rows)
        total_mobile = sum(r["entities"]["mobile_total"] for r in active_rows)
        total_workers = sum(r["entities"]["workers_total"] for r in active_rows)
        total_queued_units = sum(r["production"]["queued_unit_count"] for r in active_rows)
        total_queued_units_unblocked = sum(r["production"]["queued_units_unblocked"] for r in active_rows)
        can_produce_side = any(r["production"]["can_continue_producing"] for r in active_rows)

        sides_out[slabel] = {
            "side": slabel,
            "seats": seats_in_side,
            "active_seats": active_in_side,
            "defeated_seats": defeated_in_side,
            "active": bool(active_in_side),
            "partially_defeated": bool(active_in_side and defeated_in_side),
            "alive_entity_count": side_alive_count,
            "total_pop": total_pop,
            "total_mobile": total_mobile,
            "total_workers": total_workers,
            "total_buildings_completed": sum(r["entities"]["buildings_completed"] for r in active_rows),
            "total_producer_buildings_completed": sum(
                r["entities"]["producer_buildings_completed"] for r in active_rows
            ),
            "total_queued_units": total_queued_units,
            "total_queued_units_unblocked": total_queued_units_unblocked,
            "can_continue_producing": can_produce_side,
            "flags": {
                "all_active_zero_pop": bool(active_in_side) and total_pop == 0,
                "no_mobile_units": bool(active_in_side) and total_mobile == 0,
                "no_workers": bool(active_in_side) and total_workers == 0,
                "only_buildings": bool(
                    elimination_enabled and side_alive_count and side_alive_mobile == 0
                ),
                "only_producer_buildings": bool(
                    elimination_enabled
                    and side_alive_count
                    and all(
                        r["flags"]["only_producer_buildings"]
                        for r in active_rows
                        if r["survival"]["alive_entity_count"] > 0
                    )
                ),
                "kept_alive_by_producer_rule": bool(
                    elimination_enabled
                    and side_alive_count
                    and all(
                        r["flags"]["kept_alive_by_producer_rule"]
                        for r in active_rows
                        if r["survival"]["alive_entity_count"] > 0
                    )
                ),
                "only_garrisoned": bool(
                    elimination_enabled
                    and side_alive_count
                    and side_alive_garrisoned == side_alive_count
                ),
                "only_foundations": bool(
                    elimination_enabled
                    and side_alive_count
                    and side_alive_foundations == side_alive_count
                ),
                "unable_to_produce_or_gather": bool(
                    active_in_side and not can_produce_side and total_workers == 0
                ),
            },
        }

    # Combat & engagement summary (strictly actual event evidence; never count order intent as fired)
    total_fires = int(world.counts.get("fire", 0))
    total_misses = int(world.counts.get("miss", 0))
    total_damage = int(world.counts.get("damage", 0))
    total_deaths = int(world.counts.get("death", 0))
    any_combat_in_match = (total_fires + total_misses + total_damage + total_deaths) > 0

    if trace_data is not None:
        r = trace_data["recent"]
        lt = trace_data["last_ticks"]
        if not trace_data["diplomacy_timeline_ok"]:
            unknowns.append({
                "field": "combat.diplomacy_timeline",
                "scope": "match",
                "reason": "relations_pact_state_mismatch",
            })
        if r["unattributed_combat_events"] > 0:
            unknowns.append({
                "field": "combat.recent.unattributed_combat_events",
                "scope": "match",
                "reason": "combat_events_missing_owner_mapping",
            })

        fire_edges_all = set(r["fire_edges"])
        damage_edges_all = set(r["damage_edges"])
        active_fire_edges = {
            (a, b) for a, b in fire_edges_all
            if a in active_sides_set and b in active_sides_set and a != b
        }
        active_damage_edges = {
            (a, b) for a, b in damage_edges_all
            if a in active_sides_set and b in active_sides_set and a != b
        }
        reciprocal_damage_pairs = _reciprocal_pairs(active_damage_edges)
        has_damage_cycle = _has_directed_cycle(active_damage_edges)
        mutual_combat = bool(active_damage_edges) and has_damage_cycle
        mutual_attrition = mutual_combat
        one_sided_combat = bool(active_damage_edges) and not has_damage_cycle
        any_hostile_in_match = lt["hostile_combat"] is not None

        if mutual_combat:
            combat_status = "mutual_combat"
        elif one_sided_combat:
            combat_status = "one_sided_combat"
        elif end_combat["shots_between_active_sides"] > 0 or end_combat["shots_in_flight"] > 0:
            combat_status = "shots_in_flight_only"
        elif active_fire_edges:
            combat_status = "no_effective_damage"
        elif any_hostile_in_match:
            combat_status = "combat_ceased"
        else:
            combat_status = "no_combat"

        all_edges = fire_edges_all | damage_edges_all
        last_hostile = lt["hostile_combat"]
        last_effective = lt["hostile_effective_damage"]
        recent_out = {
            "status": "ok",
            "window_s": _num(recent_s),
            "window_start_tick": r["window_start_tick"],
            "window_end_tick": r["window_end_tick"],
            "fire": r["fire"],
            "miss": r["miss"],
            "damage": r["damage"],
            "damage_actual": _num(r["damage_actual"]),
            "death": r["death"],
            "hostile_fire": r["hostile_fire"],
            "hostile_miss": r["hostile_miss"],
            "hostile_damage": r["hostile_damage"],
            "hostile_effective_damage": r["hostile_effective_damage"],
            "hostile_zero_damage": r["hostile_zero_damage"],
            "hostile_damage_actual": _num(r["hostile_damage_actual"]),
            "hostile_deaths": r["hostile_deaths"],
            "trained": r["trained"],
            "constructed": r["constructed"],
            "delivery": r["delivery"],
            "fire_edges": sorted([a, b] for a, b in fire_edges_all),
            "damage_edges": sorted([a, b] for a, b in damage_edges_all),
            "active_fire_edges": sorted([a, b] for a, b in active_fire_edges),
            "active_damage_edges": sorted([a, b] for a, b in active_damage_edges),
            "reciprocal_damage_pairs": reciprocal_damage_pairs,
            "has_damage_cycle": has_damage_cycle,
            "attacker_sides": sorted({a for a, _ in all_edges}),
            "victim_sides": sorted({b for _, b in all_edges}),
            "active_attacker_sides": sorted({a for a, _ in active_damage_edges}),
            "active_victim_sides": sorted({b for _, b in active_damage_edges}),
            "mutual_combat": mutual_combat,
            "mutual_attrition": mutual_attrition,
            "one_sided_combat": one_sided_combat,
            "unattributed_combat_events": r["unattributed_combat_events"],
        }
        last_ticks_out = {
            "status": "ok",
            "fire_tick": lt["fire"],
            "damage_tick": lt["damage"],
            "death_tick": lt["death"],
            "hostile_combat_tick": last_hostile,
            "hostile_effective_damage_tick": last_effective,
            "since_last_hostile_combat_s": (
                _num((world.tick - last_hostile) / world.hz) if last_hostile is not None else None
            ),
            "since_last_effective_damage_s": (
                _num((world.tick - last_effective) / world.hz) if last_effective is not None else None
            ),
            "trained_tick": lt["trained"],
            "constructed_tick": lt["constructed"],
            "delivery_tick": lt["delivery"],
            "defeated_tick": lt["defeated"],
        }
    elif not any_combat_in_match:
        if end_combat["shots_between_active_sides"] > 0 or end_combat["shots_in_flight"] > 0:
            combat_status = "shots_in_flight_only"
        else:
            combat_status = "no_combat"

        econ_events_present = (
            world.counts.get("trained", 0)
            + world.counts.get("constructed", 0)
            + world.counts.get("delivery", 0)
        ) > 0
        defeated_tick_known = (
            max((d["tick"] for d in eg.defeats.values() if d.get("tick") is not None), default=None)
            if eg is not None
            else None
        )
        defeated_tick_unknown = world.counts.get("defeated", 0) > 0 and defeated_tick_known is None
        recent_out = {
            "status": "partial" if econ_events_present else "ok",
            "window_s": _num(recent_s),
            "window_start_tick": recent_start,
            "window_end_tick": world.tick,
            "fire": 0,
            "miss": 0,
            "damage": 0,
            "damage_actual": 0,
            "death": 0,
            "hostile_fire": 0,
            "hostile_miss": 0,
            "hostile_damage": 0,
            "hostile_effective_damage": 0,
            "hostile_zero_damage": 0,
            "hostile_damage_actual": 0,
            "hostile_deaths": 0,
            "trained": None if world.counts.get("trained", 0) else 0,
            "constructed": None if world.counts.get("constructed", 0) else 0,
            "delivery": None if world.counts.get("delivery", 0) else 0,
            "fire_edges": [],
            "damage_edges": [],
            "active_fire_edges": [],
            "active_damage_edges": [],
            "reciprocal_damage_pairs": [],
            "has_damage_cycle": False,
            "attacker_sides": [],
            "victim_sides": [],
            "active_attacker_sides": [],
            "active_victim_sides": [],
            "mutual_combat": False,
            "mutual_attrition": False,
            "one_sided_combat": False,
            "unattributed_combat_events": 0,
        }
        reason = trace_info["reason"] or "trace_unavailable"
        if econ_events_present:
            unknowns.append({
                "field": "combat.recent.economy_activity",
                "scope": "match",
                "reason": reason,
            })
        if defeated_tick_unknown:
            unknowns.append({
                "field": "combat.last_ticks.defeated_tick",
                "scope": "match",
                "reason": reason,
            })
        last_ticks_out = {
            "status": "partial" if (econ_events_present or defeated_tick_unknown) else "ok",
            "fire_tick": None,
            "damage_tick": None,
            "death_tick": None,
            "hostile_combat_tick": None,
            "hostile_effective_damage_tick": None,
            "since_last_hostile_combat_s": None,
            "since_last_effective_damage_s": None,
            "trained_tick": None,
            "constructed_tick": None,
            "delivery_tick": None,
            "defeated_tick": defeated_tick_known,
        }
    else:
        # Combat happened according to world.counts, but trace is missing or incomplete.
        # Never fabricate mutual/one-sided combat from end-state attack intent without trace.
        combat_status = "unknown"
        reason = trace_info["reason"] or "trace_unavailable"
        unknowns.append({
            "field": "combat.recent",
            "scope": "match",
            "reason": reason,
        })
        unknowns.append({
            "field": "combat.last_ticks",
            "scope": "match",
            "reason": reason,
        })
        defeated_tick_known = (
            max((d["tick"] for d in eg.defeats.values() if d.get("tick") is not None), default=None)
            if eg is not None
            else None
        )
        recent_out = {
            "status": "unknown",
            "reason": reason,
            "window_s": _num(recent_s),
            "window_start_tick": recent_start,
            "window_end_tick": world.tick,
            "fire": None,
            "miss": None,
            "damage": None,
            "damage_actual": None,
            "death": None,
            "hostile_fire": None,
            "hostile_miss": None,
            "hostile_damage": None,
            "hostile_effective_damage": None,
            "hostile_zero_damage": None,
            "hostile_damage_actual": None,
            "hostile_deaths": None,
            "trained": None if world.counts.get("trained", 0) else 0,
            "constructed": None if world.counts.get("constructed", 0) else 0,
            "delivery": None if world.counts.get("delivery", 0) else 0,
            "fire_edges": None,
            "damage_edges": None,
            "active_fire_edges": None,
            "active_damage_edges": None,
            "reciprocal_damage_pairs": None,
            "has_damage_cycle": None,
            "attacker_sides": None,
            "victim_sides": None,
            "active_attacker_sides": None,
            "active_victim_sides": None,
            "mutual_combat": None,
            "mutual_attrition": None,
            "one_sided_combat": None,
            "unattributed_combat_events": None,
        }
        last_ticks_out = {
            "status": "unknown",
            "reason": reason,
            "fire_tick": None,
            "damage_tick": None,
            "death_tick": None,
            "hostile_combat_tick": None,
            "hostile_effective_damage_tick": None,
            "since_last_hostile_combat_s": None,
            "since_last_effective_damage_s": None,
            "trained_tick": None,
            "constructed_tick": None,
            "delivery_tick": None,
            "defeated_tick": defeated_tick_known,
        }

    # Check whether active sides are diplomatically prevented from fighting (relations)
    active_sides_list = sorted(active_sides_set)
    defeated_sides_list = sorted(set(sides_out) - active_sides_set)
    hostile_active_side_pairs = 0
    allied_active_side_pairs = 0
    for i, side_a in enumerate(active_sides_list):
        seats_a = sides_out[side_a]["active_seats"]
        for side_b in active_sides_list[i + 1:]:
            seats_b = sides_out[side_b]["active_seats"]
            if all(world.allied(a, b) for a in seats_a for b in seats_b):
                allied_active_side_pairs += 1
            else:
                hostile_active_side_pairs += 1

    # Attribution & diagnostic summary (strictly factual, never infers a winner)
    outcome_copy = deepcopy(world.outcome)
    ended_status = outcome_copy["status"]
    ended_reason = outcome_copy.get("reason")
    if ended_reason is None and eg is not None:
        ended_reason = eg.reason
    if ended_reason is None and ended_status == "timeout":
        ended_reason = "timeout"

    timed_out = ended_status == "timeout"
    all_allied_now = hostile_active_side_pairs == 0 and allied_active_side_pairs > 0
    factors = []
    if mode == "sandbox":
        factors.append("sandbox_no_elimination")
    elif len(active_sides_list) >= 2:
        factors.append("multiple_sides_still_alive")
        if any(sides_out[s]["partially_defeated"] for s in active_sides_list):
            factors.append("teammate_still_alive")
        if any(sides_out[s]["flags"]["all_active_zero_pop"] for s in active_sides_list):
            factors.append("zero_pop_side_kept_alive_by_rules")
        if any(sides_out[s]["flags"]["kept_alive_by_producer_rule"] for s in active_sides_list):
            factors.append("side_kept_alive_only_by_producer_buildings")
        if any(
            sides_out[s]["flags"]["only_buildings"]
            and not sides_out[s]["flags"]["kept_alive_by_producer_rule"]
            for s in active_sides_list
        ):
            factors.append("side_kept_alive_only_by_buildings")
        if any(sides_out[s]["flags"]["only_garrisoned"] for s in active_sides_list):
            factors.append("side_kept_alive_only_by_garrisoned_units")
        if any(sides_out[s]["flags"]["only_foundations"] for s in active_sides_list):
            factors.append("side_kept_alive_only_by_foundations")
        if any(sides_out[s]["flags"]["unable_to_produce_or_gather"] for s in active_sides_list):
            factors.append("side_unable_to_produce_or_gather")
        if any(sides_out[s]["total_queued_units_unblocked"] > 0 for s in active_sides_list):
            factors.append("production_queue_active")
        if any(
            sides_out[s]["total_queued_units"] > 0
            and sides_out[s]["total_queued_units_unblocked"] == 0
            for s in active_sides_list
        ):
            factors.append("production_queue_blocked")
        if all_allied_now:
            factors.append("active_sides_currently_allied")
        else:
            if combat_status == "mutual_combat":
                factors.append("ongoing_mutual_combat")
            elif combat_status == "one_sided_combat":
                factors.append("ongoing_one_sided_combat")
            elif combat_status == "shots_in_flight_only":
                factors.append("shots_in_flight")
            elif combat_status == "no_effective_damage":
                factors.append("fire_without_effective_damage")
            elif combat_status == "unknown":
                factors.append("combat_activity_unknown")
    elif timed_out and end_combat["shots_in_flight"] > 0 and rules_info["await_shots"]:
        factors.append("timeout_while_awaiting_shots")

    any_active_orders = any(
        players_out[str(k)]["activity"]["active_non_idle_mobile"] > 0
        for k in active_seats_all
    )
    any_active_queues = any(
        players_out[str(k)]["production"]["queued_units_unblocked"] > 0
        or players_out[str(k)]["production"]["queued_techs_unblocked"] > 0
        for k in active_seats_all
    )
    any_side_unable_to_produce = any(
        sides_out[s]["flags"]["unable_to_produce_or_gather"] for s in active_sides_list
    )

    if not timed_out:
        primary_category = f"resolved_{ended_status}"
    elif mode == "sandbox":
        primary_category = "sandbox_time_limit"
    elif len(active_sides_list) <= 1 and end_combat["shots_in_flight"] > 0 and rules_info["await_shots"]:
        primary_category = "timeout_awaiting_shots"
    elif len(active_sides_list) >= 2 and all_allied_now:
        primary_category = "diplomatic_truce_or_alliance"
    elif combat_status == "mutual_combat":
        primary_category = "active_combat_mutual"
    elif combat_status == "one_sided_combat":
        primary_category = "active_combat_one_sided"
    elif combat_status == "shots_in_flight_only":
        primary_category = "active_combat_shots_in_flight"
    elif combat_status == "no_effective_damage":
        primary_category = "combat_no_effective_damage"
    elif combat_status == "unknown":
        primary_category = "activity_unknown"
    elif any_active_queues or any_active_orders:
        primary_category = "active_non_combat"
    elif any_side_unable_to_produce:
        primary_category = "stalled_no_production"
    else:
        primary_category = "idle_stalemate"

    if (timed_out and primary_category == "idle_stalemate"
            and "all_sides_idle" not in factors):
        factors.append("all_sides_idle")

    public_rules = {k: v for k, v in rules_info.items() if not k.startswith("_")}

    return {
        "schema": SCHEMA,
        "world": {
            "seed": world.seed,
            "hz": world.hz,
            "tick": world.tick,
            "time_s": _num(world.time),
            "limit_ticks": world.limit,
            "limit_s": _num(world.limit / world.hz),
            "rules_label": world.rules.label,
            "rules_fingerprint": world.rules.fingerprint,
            "seat_count": len(world.players),
            "side_count": len(sides_out),
        },
        "outcome": outcome_copy,
        "ended_reason": ended_reason,
        "rules": public_rules,
        "trace": trace_info,
        "combat": {
            "status": combat_status,
            "totals": {
                "fire": total_fires,
                "miss": total_misses,
                "damage": total_damage,
                "death": total_deaths,
                "any_combat_in_match": any_combat_in_match,
            },
            "end_state": end_combat,
            "recent": recent_out,
            "last_ticks": last_ticks_out,
        },
        "diplomacy": {
            "relations_enabled": bool(world.systems is not None and world.systems.relations is not None),
            "hostile_active_side_pairs": hostile_active_side_pairs,
            "allied_active_side_pairs": allied_active_side_pairs,
        },
        "attribution": {
            "timed_out": timed_out,
            "primary_category": primary_category,
            "active_sides": active_sides_list,
            "defeated_sides": defeated_sides_list,
            "active_side_count": len(active_sides_list),
            "factors": factors,
        },
        "sides": sides_out,
        "players": players_out,
        "unknowns": unknowns,
    }


# ----- standalone CLI ---------------------------------------------------------------

def _cli_parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="python3 -m sim.timeout_report",
        description="Run a match or scenario and emit a read-only post-match timeout/survival audit.",
    )
    sub = cli.add_subparsers(dest="command", required=True)

    skirmish = sub.add_parser(
        "skirmish",
        help="run one case from sim.acceptance.skirmishes(seconds) and audit its ending",
    )
    skirmish.add_argument("--case", type=int, default=4, choices=(1, 2, 3, 4),
                          help="1-indexed case from sim.acceptance.skirmishes (default: 4, open 3-way)")
    skirmish.add_argument("--seed", type=int, default=17)
    skirmish.add_argument("--seconds", type=int, default=4200)
    skirmish.add_argument("--reverse", action="store_true")
    skirmish.add_argument("--rules", type=Path, help="custom sim.rules.v1 (default: standard.json)")
    skirmish.add_argument("--openings", type=Path, help="custom sim.openings.v1 (default: combined.json)")

    game = sub.add_parser("match", help="run a configurable sim.match.Match and audit its ending")
    game.add_argument("--teams", default="-,-", help="comma-separated teams, '-' for solo")
    game.add_argument("--strategies", help="comma-separated plan names per seat")
    game.add_argument("--terrain", default="open", choices=("open", "coast", "islands"))
    game.add_argument("--seed", type=int, default=0)
    game.add_argument("--seconds", type=int, default=300)
    game.add_argument("--hz", type=int, default=2)
    game.add_argument("--interval", type=float, default=3)
    game.add_argument("--cap", type=int, default=100)
    game.add_argument("--spacing", type=int, default=36)
    game.add_argument("--rotation", type=int, default=0)
    game.add_argument("--reverse", action="store_true")
    game.add_argument("--rules", type=Path)
    game.add_argument("--openings", type=Path)

    scen = sub.add_parser("scenario", help="run a JSON scenario file and audit its ending")
    scen.add_argument("file", type=Path)
    scen.add_argument("--seed", type=int)
    scen.add_argument("--rules", type=Path)

    for cmd in (skirmish, game, scen):
        cmd.add_argument("--recent-s", type=float, default=DEFAULT_RECENT_S,
                         help="recent combat lookback window in seconds (default: 60)")
        cmd.add_argument("--no-trace", action="store_true",
                         help="run with trace=False to inspect unknown-field reporting")
        cli_output.options(cmd)
    return cli


def _run_cli(args) -> dict:
    from . import acceptance, match
    from .rules import Rules
    from .run import run
    from .scenario import reset

    trace = not args.no_trace
    if args.command == "skirmish":
        if bool(args.rules) != bool(args.openings):
            raise ValueError("--rules and --openings must be provided together (or both omitted)")
        opts = (
            dict(rules=Rules.load(args.rules), book=match.openings(args.openings))
            if args.rules
            else acceptance.inputs()
        )
        games = list(acceptance.skirmishes(args.seconds))
        cfg = games[args.case - 1]
        world, controllers = match.setup(cfg, seed=args.seed, reverse=args.reverse, trace=trace, **opts)
        run(world, controllers, interval=cfg.interval)
        report = summarize(world, recent_s=args.recent_s)
        report["source"] = {
            "command": "skirmish",
            "case": args.case,
            "terrain": cfg.terrain,
            "teams": list(cfg.teams),
            "strategies": list(cfg.strategies),
            "reverse": args.reverse,
        }
        return report

    if args.command == "match":
        rules = Rules.load(args.rules)
        teams = tuple(None if t.strip() == "-" else int(t) for t in args.teams.split(","))
        plans = tuple(t.strip() for t in args.strategies.split(",")) if args.strategies else ()
        cfg = match.Match(
            teams=teams,
            strategies=plans,
            terrain=args.terrain,
            spacing=args.spacing,
            limit_s=args.seconds,
            hz=args.hz,
            interval=args.interval,
            cap=args.cap,
            rotation=args.rotation,
        )
        world, controllers = match.setup(
            cfg, seed=args.seed, rules=rules, book=args.openings, trace=trace, reverse=args.reverse
        )
        run(world, controllers, interval=cfg.interval)
        report = summarize(world, recent_s=args.recent_s)
        report["source"] = {
            "command": "match",
            "terrain": cfg.terrain,
            "teams": list(cfg.teams),
            "strategies": list(cfg.strategies),
            "reverse": args.reverse,
        }
        return report

    rules = Rules.load(args.rules)
    world = reset(args.file, seed=args.seed, rules=rules, trace=trace)
    run(world)
    report = summarize(world, recent_s=args.recent_s)
    report["source"] = {"command": "scenario", "file": str(args.file)}
    return report


def main(argv=None) -> int:
    cli = _cli_parser()
    args = cli.parse_args(argv)
    try:
        if args.output and args.output.exists():
            raise FileExistsError(f"output path already exists: {args.output}")
        from .converted import configured
        original = getattr(args, "file", None)
        configured("match" if args.command == "skirmish" else args.command, args)
        result = _run_cli(args)
        if original is not None and args.command == "scenario":
            result["source"]["file"] = str(original)
        payload = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        cli_output.emit(args, "timeout", payload)
        return 0
    except (ValueError, KeyError, TypeError, OSError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
