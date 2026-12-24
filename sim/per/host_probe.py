"""Reproducible functional checks. An idle peer is a fixture, never a match result."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict

from ..economy import audit
from ..match import Match, openings, setup
from ..rules import digest
from .host_catalog import Catalog
from .host_controller import for_match
from .language import ScriptError


def probe(program, *, config=None, catalog=None, seat=1, seed=0, seconds=0, every=1,
          reverse=False, humans=(), civ="", allow_approximate=False, auto_gather=False, budget=3_000_000,
          batch_misses=True, book=None, between_scans=False, observer=None):
    """Execute a single active script. Only aggregate orders and completion events.

    An observer (see host_accept.Evidence) sees the same run in more detail. It must
    not change an order, and the returned report does not depend on it.
    """
    if type(seconds) is not int or not 0 <= seconds <= 300 or type(every) is not int or every < 1:
        raise ValueError("expected 0..300 seconds and a positive scan interval in ticks")
    if type(between_scans) is not bool or between_scans and (not auto_gather or every < 2):
        raise ValueError("between_scans requires auto_gather and a gap between rule scans")
    cfg = config or Match(limit_s=max(60, seconds+1))
    if seat not in range(1, len(cfg.teams)+1) or seconds >= cfg.limit_s:
        raise ValueError("seat or duration outside scenario")
    catalog = catalog or Catalog()
    book = openings(book)
    world, _ = setup(cfg, rules=catalog.rules, book=book, seed=seed, trace=True, reverse=reverse)
    humans = tuple(sorted(set(humans)))
    if seat in humans:
        raise ValueError("active script cannot occupy a human slot")
    ai = for_match(program, cfg, seat, catalog=catalog, seed=seed, reverse=reverse, civ=civ, humans=humans,
                   allow_approximate=allow_approximate, auto_gather=auto_gather, budget=budget,
                   batch_misses=batch_misses, book=book)
    result = dict(schema="sim.per.probe.v2", fixture="one-active-seat", training_eligible=False,
                  digest=program.digest, defines=sorted(program.defines), rules=len(program.rules),
                  engine_rules=catalog.rules.fingerprint, catalog=catalog.digest,
                  opening_digest=digest(book), services=getattr(world.observe(seat), "modules", ()),
                  scenario=asdict(cfg), script_civ=civ, seat=seat, seed=seed, reverse=reverse,
                  seconds=seconds, every=every, humans=humans, allow_approximate=allow_approximate,
                  auto_gather=auto_gather, budget=budget)
    if between_scans:
        result["between_scans"] = True
    counts, rejects, blocked = Counter(), Counter(), Counter()
    completed, requests = [], []
    initial = world.observe(seat)
    scans, steps = 0, 0
    workforce, animal_orders = Counter(), Counter()
    for tick in range(seconds * cfg.hz + 1):
        if world.outcome is not None:
            result["error"] = "world ended before probe deadline"
            break
        scan = tick % every == 0
        if scan or between_scans:
            try:
                visible = world.observe(seat)
                orders = ai(visible) if scan else ai.allocate_idle(visible)
                if scan:
                    workforce.update(u.order.verb for u in visible.own if u.finished and
                                     catalog.rules.types[u.kind].gathers)
            except ScriptError as exc:
                result.update(error=str(exc), failed_tick=tick)
                if observer:
                    observer.failed(tick, exc)
                break
            if scan:
                scans += 1
                steps += ai.steps
                blocked.update(reason for _, _, reason in ai.blocked)
                if observer:
                    observer.scanned(tick, ai)
            receipts = world.issue({seat: orders})
            if scan:
                ai.acknowledge(tick, receipts)
            for order, (owner, actor, reason) in zip(orders, receipts, strict=True):
                if (owner, actor) != (seat, order.actor):
                    raise AssertionError("inconsistent command receipt")
                command, source = order.verb + ("/"+order.item if order.item else ""), ""
                # Host helper orders remain separate from script-authored orders.
                if not scan:
                    source = "manager"
                elif order.actor in ai.group_orders:
                    source = "groups/"+ai.group_orders[order.actor]
                elif order.actor in ai.reaction_orders:
                    source = "reaction/"+ai.reaction_orders[order.actor]
                elif order.actor in ai.builder_orders:
                    source = "builder"
                elif order.actor in ai.site_orders:
                    source = "approach"
                elif order.actor in ai.retreat_orders:
                    source = "retreat"
                elif order.actor in ai.scout_orders:
                    source = "scout"
                elif order.actor in ai.assisted:
                    source = "helper"
                if observer:
                    observer.receipt(tick, source, command, reason)
                if source:
                    command = source+"/"+command
                if reason:
                    rejects[command+"/"+reason] += 1
                else:
                    counts[command] += 1
                    if order.actor < 0:
                        animal_orders[command] += 1
                actor_key = (0 if order.actor < 0 else seat, order.actor)
                # A newly born worker may not have a PER handle until the next scan.
                actor = ai.state.memory["handles"][actor_key] if scan else actor_key
                requests.append((tick, command, actor, order.target, order.point, reason))
            if observer:
                observer.settled(tick, ai)
        if tick < seconds*cfg.hz:
            world.step()
    audit(world)
    for event in world.events:
        if event["event"] in ("constructed", "trained", "researched") and event.get("owner") == seat:
            completed.append(dict(tick=event["tick"], event=event["event"],
                                  item=event.get("kind_name", event.get("item"))))
    if world.harvest:
        taken = Counter()
        for row in world.harvest.state()["nodes"].values():
            amount = row["collected_by_owner"].get(str(seat), 0)
            if amount:
                taken[row["source"]] += amount
        # Site units before any yield conversion, not delivered inventory.
        result["harvest_drawn_by_source"] = dict(taken)
    if world.livestock:
        result["livestock_orders"] = dict(animal_orders)
        result["livestock_prepared"] = sum(e["event"] == "livestock_preparation"
                                          and e["owner"] == seat for e in world.events)
    last = world.observe(seat)
    if observer:
        observer.closed(last)
    flags = sorted(ai.state.approximations)
    result.update(ok="error" not in result, end_tick=world.tick, scans=scans, steps=steps,
                  accepted=dict(counts), rejected=dict(rejects), blocked=dict(blocked),
                  completed=completed, xs_calls=ai.state.counters["xs-script-call"],
                  worker_observations=dict(workforce),
                  resource_order=["food", "wood", "gold", "stone"],
                  accounts={k: tuple(v) for k, v in world.players[seat].totals.items()},
                  deliveries=sum(e["event"] == "delivery" and e["actor"] >> 32 == seat
                                 for e in world.events),
                  xs_default_reads=ai.state.xs.default_reads, order_digest=digest(requests),
                  trace_digest=ai.state.trace.chain.hex(), approximations=flags,
                  initial_stock=initial.stock, final_stock=last.stock,
                  initial_population=initial.pop, final_population=last.pop)
    return result
