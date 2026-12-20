"""Optional per-site rate limit. Ripening never adds resources to the world."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from .rules import integer, number


@dataclass(frozen=True, slots=True)
class Growth:
    """How fast the finite stock becomes available, including when its worker is away."""
    rate: float
    capacity: int
    initial: int = 0
    civilizations: tuple[tuple[str, float], ...] = ()

    @classmethod
    def parse(cls, data):
        fields = {"rate", "capacity", "initial", "civilizations"}
        if not isinstance(data, dict) or set(data) - fields or not {"rate", "capacity"} <= data.keys():
            raise ValueError("invalid growth settings")
        boosts = data.get("civilizations", {})
        if not isinstance(boosts, dict) or any(not isinstance(k, str) or not k for k in boosts):
            raise ValueError("expected civilization names in growth settings")
        return cls(data["rate"], data["capacity"], data.get("initial", 0), tuple(sorted(boosts.items())))

    def __post_init__(self):
        if number(self.rate) <= 0 or integer(self.initial) > integer(self.capacity, 1):
            raise ValueError("invalid growth rate, initial stock or capacity")
        for _, multiplier in self.civilizations:
            if number(multiplier) <= 0:
                raise ValueError("expected a positive growth multiplier")

    def export(self):
        row = dict(rate=self.rate, capacity=self.capacity, initial=self.initial)
        if self.civilizations:
            row["civilizations"] = dict(self.civilizations)
        return row

    def produced(self, world, node, ticks):
        # The producing field's owner sets its rate. Neutral map nodes
        # cannot be accelerated by choosing a particular gatherer.
        host = world.units.get(node.farm)
        factor = 1
        if host and self.civilizations:
            civ = world.players[host.owner].slot.civ
            factor = dict(self.civilizations).get(civ, 1)
        return Fraction(str(self.rate)) * Fraction(str(factor)) * ticks / world.hz


@dataclass(slots=True)
class Ripe:
    tick: int
    amount: Fraction

    @classmethod
    def start(cls, rule, tick, remaining):
        return None if rule is None else cls(tick, Fraction(min(remaining, rule.initial)))

    def advance(self, rule, world, node):
        if world.tick < self.tick:
            raise ValueError("growth clock moved backwards")
        maximum = min(node.amount, rule.capacity)
        if self.tick < world.tick and self.amount < maximum:
            self.amount += rule.produced(world, node, world.tick - self.tick)
        self.amount = min(self.amount, Fraction(maximum))
        self.tick = world.tick

    def limit(self, work, credit, scale, space):
        # Unfinished work stays with the worker, not in the site's ledger.
        # Reserve an actual unit only on collection, like ordinary resources.
        possible = min(space * scale, self.amount.numerator * scale // self.amount.denominator)
        return min(work, max(0, possible - credit))

    def export(self):
        return [self.tick, self.amount.numerator, self.amount.denominator]

    @classmethod
    def load(cls, rule, raw, remaining, last_tick):
        if not isinstance(raw, list) or len(raw) != 3:
            raise ValueError("invalid growth state")
        tick = integer(raw[0])
        amount = Fraction(integer(raw[1]), integer(raw[2], 1))
        if amount > min(rule.capacity, remaining):
            raise ValueError("ripe amount exceeds capacity or remaining stock")
        if last_tick is not None and not last_tick <= tick <= last_tick + 1:
            raise ValueError("growth tick inconsistent with harvest clock")
        return cls(tick, amount)
