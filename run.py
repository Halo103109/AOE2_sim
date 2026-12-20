"""Controller loop and aggregate outcomes, shared by arena and economy-enabled games."""
from __future__ import annotations

from collections import Counter
from .economy import audit
from .rules import number


def run(w, controllers=None, *, interval=1, until=None, sample=None):
    """A controller takes only its own View. Never expose the opponent's current intent."""
    controllers = controllers or {}
    if set(controllers) - w.players.keys():
        raise ValueError("controller for unknown player")
    every = w.ticks(number(interval, .001))
    end = w.limit if until is None else w.ticks(number(until))
    if abs(every / w.hz - interval) > 1e-8 or (until is not None and abs(end/w.hz-until) > 1e-8):
        raise ValueError("interval and end must align with world ticks")
    if end < w.tick:
        raise ValueError("time cannot go backwards")
    if sample:
        sample(w)
    while w.outcome is None and w.tick < end:
        views = {slot: w.observe(slot) for slot in sorted(controllers) if not w.players[slot].defeated}
        actions = {slot: tuple(controllers[slot](view)) for slot, view in views.items()}
        w.advance(actions, until=min(w.tick + every, end) / w.hz)
        if sample:
            sample(w)
    audit(w)
    return report(w)


def report(w):
    result = w.result()
    rows = {}
    for slot, p in w.players.items():
        living = [u for u in w.units.values() if u.owner == slot]
        hp = Counter()
        for u in living:
            hp[u.kind] += u.hp
        lost = {kind: n for (owner, kind), n in w.losses.items() if owner == slot}
        made = {kind: n for (owner, kind), n in w.produced.items() if owner == slot}
        # Value remaining uses surviving fractions of each unit's original investment.
        hp_value = sum(sum(p.types[u.kind].cost) * u.hp / p.types[u.kind].hp for u in living)
        built = {kind: n for (owner, kind), n in w.constructed.items() if owner == slot}
        renewed = {kind: n for (owner, kind), n in w.renewed.items() if owner==slot}
        eras = {age: tick/w.hz for age, tick in w.ages[slot].items()}
        rows[str(slot)] = dict(team=p.slot.team, alive=dict(Counter(u.kind for u in living)),
                               built=built, renewed=renewed, era_s=eras, peak_pop=w.peak_pop[slot],
                               remaining_hp=dict(hp), hp_value=round(hp_value, 4),
                               lost=lost, loss_value=sum(sum(p.types[k].cost)*n for k, n in lost.items()),
                               produced=made, stock=tuple(p.stock), age=p.age, techs=tuple(p.techs),
                               pop=p.pop, housing=p.limit, totals={k: tuple(v) for k,v in p.totals.items()})
        if p.slot.civ:
            rows[str(slot)]["civ"] = p.slot.civ
    result["players"] = rows
    if w.systems is not None:
        # Referee summary of attached modules: standings, prices, pacts.
        result["systems"] = w.systems.report(w)
    return result
