"""Opt-in, seat-local diagnostic. Every purchase is a normal renew command."""
from collections import Counter
from dataclasses import dataclass

from sim import Order


@dataclass(frozen=True)
class _Harvest:
    site: int
    handle: int
    command: tuple
    remaining: int
    carried: int
    final: bool


class FarmAuto:
    """Watch one seat, once per tick. Fork a copy with the session, or start cold."""

    def __init__(self, seat):
        if type(seat) is not int or seat < 1:
            raise ValueError("expected a positive seat ID")
        self.seat = seat
        self.tick = -1
        self.food = 0
        self.workers = {}

    def batch(self, view, rules, orders=(), *, enabled=False, free_stock=None, reserved=()):
        """Return the complete command batch, always preferring explicit orders.

        Supply stock net of all reservations. None vetoes the feature, as do
        disabled scripts and unconfirmed budgets. Reserved worker IDs, farm IDs
        and negative resource handles prevent automatic use of those objects.
        """
        primary = tuple(orders)
        extra = self._observe(view, rules, view.stock[0], enabled,
                              None if primary else free_stock, reserved)
        return primary or extra

    def after_orders(self, before, settled, rules, orders, *, enabled=False,
                     free_stock=None, reserved=()):
        """Return only additional renewals after this seat's orders have settled.

        Observe one tick with this method OR batch, never both. Pass all attempted
        orders (including refusals), the two same-tick seat views, and free stock
        after receipts and reservations. Unknown permissions or unsettled commands
        require a veto. Never reissue the original orders with the result.
        """
        if before.owner != self.seat or settled.owner != self.seat:
            raise ValueError("wrong seat")
        if before.tick != settled.tick:
            raise ValueError("expected observations from a single tick")
        held = set(reserved)
        for order in orders:
            held.update((order.actor, order.target))
        return self._observe(settled, rules, before.stock[0], enabled, free_stock, held)

    def _observe(self, view, rules, food_before, enabled, free_stock, reserved):
        if view.owner != self.seat:
            raise ValueError("wrong seat")
        if type(enabled) is not bool:
            raise ValueError("expected a boolean switch")
        previous = self.workers if view.tick == self.tick + 1 else {}
        # Separate the preceding step's deliveries from this tick's spending.
        gained = food_before - self.food
        self.tick, self.food, self.workers = view.tick, view.stock[0], {}
        if (not enabled or free_stock is None or self.seat not in view.active_players
                or getattr(view, "resign_pending", False)
                or not any(u.kind == "mill" and u.finished for u in view.own)):
            return ()
        budget = list(free_stock)
        if (len(budget) != len(view.stock)
                or any(type(x) is not int or not 0 <= x <= cap for x, cap in zip(budget, view.stock))):
            raise ValueError("expected a free budget within seat stock")

        visible = {key: amount for key, kind, _, amount, medium, seen in view.resources
                   if seen == view.tick and kind == "food" and medium == "land"}
        fields = {u.resource_id: u.id for u in view.own
                  if u.kind == "farm" and u.finished and u.resource_id in visible}
        if not fields:
            return ()
        serials = {uid: (serial, tick) for uid, serial, tick in view.commands}
        claims = Counter(u.order.target for u in view.own if u.order.verb == "gather")
        held = set(reserved)
        held.update(u.order.target for u in view.own if u.order.verb in ("finish", "repair"))
        result = []
        cost = None
        for worker in sorted(view.own, key=lambda u: u.id):
            old = previous.get(worker.id)
            gathering = worker.order.verb == "gather"
            if worker.inside or worker.id not in serials or not (gathering or old):
                continue
            key = worker.order.target if gathering else old.handle
            site = fields.get(key)
            if site is None or not held.isdisjoint((worker.id, site, key)):
                continue
            serial = serials[worker.id]
            same = old and (old.site, old.handle, old.command) == (site, key, serial)
            if gathering:
                if claims[key] != 1 or (worker.cargo and worker.cargo_kind != "food"):
                    continue
                # Arm only on the actual last pickup. A later drop command keeps
                # the gather task but changes its serial, invalidating the haul.
                final = bool(same and visible[key] == 0 and (
                    old.remaining > 0 and worker.cargo > old.carried
                    or old.final and worker.cargo == old.carried))
                self.workers[worker.id] = _Harvest(site, key, serial, visible[key], worker.cargo, final)
                continue
            if (not same or not old.final or worker.order.verb != "idle" or worker.cargo
                    or claims[key] or visible[key] != 0 or not 0 < old.carried <= gained):
                continue
            if cost is None:
                types, _, _, _, aliases, disabled = rules.profile(view.civ, view.techs)
                if "farm" in disabled or "farm" in view.disabled or "farm" in aliases:
                    continue
                cost = types["farm"].cost
            if all(price <= left for price, left in zip(cost, budget)):
                result.append(Order(worker.id, "renew", site))
                held.add(site)
                gained -= old.carried
                budget = [left - price for left, price in zip(budget, cost)]
        return tuple(result)
