"""Opt-in, seat-private receipts for allied resource transfers."""
from dataclasses import dataclass, fields

from .relations import RelationView
from .rules import RESOURCES


@dataclass(frozen=True, slots=True)
class AidView(RelationView):
    # Cumulative *received* amounts for this seat, keyed by donor, in F/W/G/S.
    received: tuple[tuple[int, tuple[int, ...]], ...] = ()
    market: str | None = None
    tax: int = 0


def quote(amount, available, rate):
    """Net request. Return (delivered, fee), capped by the spendable budget."""
    net = min(amount, available * 100 // (100 + rate))
    return net, (net * rate + 99) // 100


class Aid:
    """Per-pair totals are bounded by seats and resources, independent of game length."""

    def __init__(self, settings):
        if set(settings) - {"rates"}:
            raise ValueError("unknown aid setting")
        rates = settings.get("rates", {})
        if not isinstance(rates, dict) or not all(
                type(tech) is str and tech.strip() and type(rate) is int and 0 <= rate <= 99
                for tech, rate in rates.items()):
            raise ValueError("aid rates must map research names to integer percentages in [0,99]")
        self.rates = dict(rates)
        self.received = {}

    def rate(self, player, default):
        return min([default] + [self.rates[t] for t in player.techs if t in self.rates])

    def credit(self, payer, recipient, index, net):
        if net:
            amounts = self.received.setdefault((recipient, payer), [0] * len(RESOURCES))
            amounts[index] += net

    def public(self, relations, player, owner, exchange):
        values = {field.name: getattr(relations, field.name) for field in fields(RelationView)}
        records = tuple((payer, tuple(amounts))
                        for (recipient, payer), amounts in sorted(self.received.items())
                        if recipient == owner)
        return AidView(**values, received=records, market=exchange.config["market"],
                       tax=self.rate(player, exchange.config["tribute_tax"]))

    def state(self):
        return {"received": [[to, payer, *amounts]
                             for (to, payer), amounts in sorted(self.received.items())]}

    def audit(self, w, exchange):
        rows = {k: [0] * len(RESOURCES) for k in w.players}
        cols = {k: [0] * len(RESOURCES) for k in w.players}
        for (to, payer), amounts in self.received.items():
            if (payer == to or payer not in cols or to not in rows
                    or len(amounts) != len(RESOURCES)
                    or any(type(v) is not int or v < 0 for v in amounts)):
                raise AssertionError("invalid aid receipt")
            for i, n in enumerate(amounts):
                rows[to][i] += n
                cols[payer][i] += n
        zero = (0,) * len(RESOURCES)
        for owner, received in rows.items():
            metrics = exchange.metrics.get(owner, {})
            for i, amount in enumerate(received):
                if amount != metrics.get("tribute_received", zero)[i]:
                    raise AssertionError("aid receipt not conserved")
                sent = metrics.get("tribute_sent", zero)[i]
                tax = metrics.get("tribute_tax", zero)[i]
                if cols[owner][i] + tax != sent:
                    raise AssertionError("aid payer not conserved")
