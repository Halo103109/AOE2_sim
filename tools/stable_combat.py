"""Referee-only attribution for the two-seat stable probe. Never sent to a policy."""
from collections import Counter
from copy import copy

from sim.combat import can_fire
from sim.posture import PASSIVE, eligible


def _role(spec):
    if spec.footprint:
        return "building"
    if spec.gathers or spec.group == "worker":
        return "worker"
    return "army" if eligible(spec) else "other"


def contact(battle):
    """A position sample, after the frame's sight refresh and before the next decision.

    Being in range says nothing about cooldown, wind-up or the next order. Without
    posture the host remembers requested stances but the world does not apply them.
    """
    w = battle.world
    posture = w.systems.posture if w.systems else None
    result = []
    for k in (1, 2):
        memory = battle.s.controllers[k].state.memory
        poses, handles = memory.get("poses", {}), memory.get("handles", {})
        enemies = [w.units[i] for i in w.players[k].visible if i in w.units
                   and not w.units[i].inside and not w.allied(k, w.units[i].owner)]
        idle = [u for u in w.units.values() if u.owner == k and not u.inside
                and u.order.verb == "idle" and eligible(w.spec(u))]
        near = [u for u in idle if any(can_fire(u, v, w.spec(u), w.spec(v)) for v in enemies)]
        if posture is None:
            passive = sum(poses.get(handles.get((k, u.id)), (None, None))[1] == PASSIVE for u in near)
        else:
            passive = sum(posture.stance(u) == PASSIVE for u in near)
        fixed = [u for u in w.units.values() if u.owner == k and w.spec(u).footprint
                 and u.order.verb == "idle" and u.ready <= w.tick + 1]
        idle_defenses = sum(any(can_fire(u, v, w.spec(u), w.spec(v)) for v in enemies) for u in fixed)
        result.append(dict(seat=k, visible_enemies=len(enemies), idle_army=len(idle),
                           idle_defenses_in_range=idle_defenses,
                           idle_in_range=len(near), passive_in_range=passive))
    return dict(tick=w.tick, stance_source="world" if posture else "host_memory", seats=result)


def sample_population(battle, tick, samples):
    """Read the views already delivered to each script, never create or change one."""
    for k in (1, 2):
        c = battle.s.controllers[k]
        view = c.last_view
        if view is None or view.tick != tick:
            continue
        # Mirror the host's foreign population estimate. Never substitute
        # the referee population or use the opponent's private type table.
        seen = sum(c.support.rules.types[u.kind].pop for u in view.visible if u.owner == 3-k and u.finished)
        samples[k].append((tick, view.pop, seen))


def population_window(samples, start):
    recent = [(own, seen) for tick, own, seen in samples if tick >= start]
    if not recent:
        return dict(scans=0, own=None, visible_opponent=None)
    own, seen = zip(*recent)
    return dict(scans=len(recent), own=[min(own), max(own)], visible_opponent=[min(seen), max(seen)])


def sample_passengers(controller, tick, samples):
    """Failed reservations precede submission. They have no World receipt."""
    if controller.last_view is None or controller.last_view.tick != tick:
        return
    blocked = controller.blocked.count(("up-target-point", "14", "carrier_already_reserved"))
    if blocked:
        samples.append((tick, blocked))


def passenger_conflicts(samples, start):
    """Count attempts and distinct affected scans, never infer the number of people."""
    return dict(attempts=sum(n for _, n in samples), scans=len(samples),
                first_tick=samples[0][0] if samples else None,
                recent_attempts=sum(n for t, n in samples if t >= start),
                recent_scans=sum(t >= start for t, _ in samples))


def _seat(world, controller, seat):
    player = world.players[seat]
    living = [u for u in world.units.values() if u.owner == seat]
    military = [u for u in living if eligible(world.spec(u))]
    workers = [u for u in living if _role(world.spec(u)) == "worker"]
    game = world.systems.endgame if world.systems else None
    survivors = None
    if game is not None and game.mode(world) != "sandbox":
        if game.tick is None:
            # At tick 0 the derived sets are not bound yet. Keep the world untouched.
            game = copy(game)
            game._bind(world)
        # Use the same eligibility predicate as Endgame.finish, including garrisons,
        # completed producers and the actual configuration for this world.
        survivors = Counter("building" if world.spec(u).footprint else "mobile"
                            for u in living if game._alive(world, u, game.mode(world)))
        survivors = {k: survivors[k] for k in ("mobile", "building")}
    return dict(seat=seat, age=player.age, population=player.pop, stock=list(player.stock),
                defeated=player.defeated, defeat=game.defeats.get(seat) if game else None,
                eligible_survivors=survivors, army=len(military), workers=len(workers),
                workers_inside=sum(bool(u.inside) for u in workers), last_delivery_tick=None,
                army_garrisoned=sum(bool(u.inside) for u in military),
                army_idle_outside=sum(not u.inside and u.order.verb == "idle" for u in military),
                resign_calls=controller.state.counters.get("resign", 0),
                resign_accepted=0, resign_rejected=0, army_orders=Counter(),
                rally_orders=0, unload_orders=0, passenger_exits=0,
                farm_renewal=dict(accepted=0, payments=0, wood=0, completed=0),
                rejected_by_reason=Counter(), first_rejected_tick=None,
                age_ticks={}, deaths=Counter(), army_fire=0, damage_by_source=Counter(), last_damage_tick=None,
                army_damage_by_target=Counter(), first_army_damage_tick=None, last_army_damage_tick=None,
                army_damage_per_10min=[0] * ((world.tick + 600 * world.hz - 1) // (600 * world.hz)),
                recent_orders=0, recent_army_orders=Counter(),
                recent_damage=0, recent_army_damage=0, recent_damage_by_source=Counter(),
                building_fire=0, guard_resumed=0, first_guard_tick=None, fired_after_guard=0,
                first_guard_fire_tick=None)


def evidence(battle):
    """Use the birth role even after an upgrade, death or a late projectile impact.

    Orders at tick t precede physics tick t+1. The trailing ten minutes include
    commands at the left endpoint, damage at the right endpoint, never both.
    """
    w = battle.world
    if not w.trace or set(w.players) != {1, 2}:
        raise ValueError("expected a traced duel")
    seats = {k: _seat(w, battle.s.controllers[k], k) for k in (1, 2)}
    cutoff = max(0, w.tick - 600 * w.hz)
    roles = {}
    farms = set()
    farm_ledger = Counter()
    awaiting_fire = set()
    for e in w.events:
        event, actor, t = e["event"], e["actor"], e["tick"]
        if event == "spawn":
            roles[actor] = _role(w.rules.types[e["kind_name"]])
            if e["kind_name"] == "farm":
                farms.add(actor)
        elif event == "reseeding" and actor in farms:
            row = seats[e["owner"]]["farm_renewal"]
            row["payments"] += 1
            farm_ledger[t, e["owner"], actor, e["builder"]] += 1
            row["wood"] += e["cost"][1]
        elif event == "renewed" and actor in farms:
            seats[e["owner"]]["farm_renewal"]["completed"] += 1
        elif event == "researched" and e["age"] > w.players[e["owner"]].slot.age:
            seats[e["owner"]]["age_ticks"].setdefault(str(e["age"]), t)
        elif event == "delivery" and e["amount"] > 0:
            seats[actor >> 32]["last_delivery_tick"] = t
        elif event == "unloaded":
            seats[actor >> 32]["passenger_exits"] += 1
        elif event == "death":
            seats[e["owner"]]["deaths"][e["reason"]] += 1
        elif event in ("accepted", "rejected"):
            row = seats[e["owner"]]
            if event == "rejected":
                row["rejected_by_reason"][e["reason"]] += 1
                if row["first_rejected_tick"] is None:
                    row["first_rejected_tick"] = t
            if e["verb"] == "resign":
                row["resign_" + event] += 1
            if event == "accepted":
                if e["verb"] == "renew" and e["target"] in farms:
                    row["farm_renewal"]["accepted"] += 1
                    farm_ledger[t, e["owner"], e["target"], actor] -= 1
                if e["verb"] in ("rally", "unload"):
                    row[e["verb"] + "_orders"] += 1
                if e["verb"] in ("attack", "guard", "idle", "move", "assault"):
                    awaiting_fire.discard(actor)
                recent = cutoff <= t < w.tick
                row["recent_orders"] += int(recent)
                if roles.get(actor) == "army":
                    row["army_orders"][e["verb"]] += 1
                    if recent:
                        row["recent_army_orders"][e["verb"]] += 1
        elif event == "guard_resumed":
            awaiting_fire.add(actor)
            row = seats[actor >> 32]
            row["guard_resumed"] += 1
            if row["first_guard_tick"] is None:
                row["first_guard_tick"] = t
        elif event == "fire" and roles.get(actor) in ("army", "building"):
            row = seats[actor >> 32]
            row[roles[actor] + "_fire"] += 1
            if actor in awaiting_fire:
                # Count once, before any explicit change of fire orders.
                awaiting_fire.remove(actor)
                row["fired_after_guard"] += 1
                if row["first_guard_fire_tick"] is None:
                    row["first_guard_fire_tick"] = t
        elif (event == "damage" and e["damage"] > 0 and type(actor) is int
              and type(e["target"]) is int and {actor >> 32, e["target"] >> 32} == {1, 2}):
            row = seats[actor >> 32]
            role = roles.get(actor, "unknown")
            row["damage_by_source"][role] += 1
            row["last_damage_tick"] = t
            if t > cutoff:
                row["recent_damage"] += 1
                row["recent_damage_by_source"][role] += 1
            if role == "army":
                row["army_damage_by_target"][roles.get(e["target"], "unknown")] += 1
                if row["first_army_damage_tick"] is None:
                    row["first_army_damage_tick"] = t
                # Right-closed intervals, including any final partial interval.
                row["army_damage_per_10min"][(t - 1) // (600 * w.hz)] += 1
                row["last_army_damage_tick"] = t
                row["recent_army_damage"] += int(t > cutoff)
    return dict(recent_from_tick=cutoff, recent_to_tick=w.tick, seats=list(seats.values()),
                farm_receipts_match=not any(farm_ledger.values()))
