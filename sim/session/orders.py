"""A seat submits commands exclusively in its own observation namespace."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import astuple, dataclass
from types import FunctionType

from ..model import Order, Tribute
from ..relations import DIPLOMACY
from ..rules import integer, number


# Module verb -> module that must be attached before its target must be an own unit.
OWN_TARGET = {"repair": "construction", "store_relic": "objectives"}


class _Serial:
    """``receipt.serial``: the ``model.Row.serial`` of the same command.

    No dataclass field, like ``View.commands``, so records and digests of receipts stay as they were.
    """
    __slots__ = ("serial",)

    def __post_init__(self):
        object.__setattr__(self, "serial", None)

    def __reduce__(self):
        return executed, (*astuple(self), self.serial)


def executed(actor, verb, accepted, reason, serial):
    """The receipt of a command that a World has just answered."""
    receipt = Receipt(actor, verb, accepted, reason)
    object.__setattr__(receipt, "serial", serial)
    return receipt


@dataclass(frozen=True, slots=True)
class Receipt(_Serial):
    actor: int
    verb: str
    accepted: bool
    reason: str


def _constant(value):
    if type(value) in (int, str, float, bytes, bool, type(None)):
        return True
    return type(value) in (tuple, frozenset) and all(_constant(v) for v in value)


def copy_policy(callback):
    """State belongs to the game, including through a fork or a failed step."""
    if not callable(callback):
        raise TypeError("a policy must be callable")
    clone = deepcopy(callback)
    if clone is callback and not (type(callback) is FunctionType and not callback.__dict__
                                  and not callback.__closure__ and _constant(callback.__defaults__)
                                  and all(_constant(v) for v in (callback.__kwdefaults__ or {}).values())):
        raise TypeError("use a pure function or a deepcopyable callable object for policy state")
    return clone


def seat_list(seats, allowed):
    ids = tuple(integer(k, 1) for k in seats)
    if len(set(ids)) != len(ids) or not set(ids) <= set(allowed):
        raise ValueError("expected distinct existing seats")
    return tuple(sorted(ids))


def parse_order(raw, *, livestock=()):
    if isinstance(raw, dict):
        try:
            raw = (Tribute if "amount" in raw else Order)(**raw)
        except TypeError as exc:
            raise ValueError("unknown or missing command field") from exc
    if type(raw) not in (Order, Tribute):
        raise TypeError("expected an Order or an order object")
    if type(raw.actor) is not int or raw.actor not in livestock:
        integer(raw.actor, 1)
    if type(raw.target) is not int or type(raw.item) is not str or type(raw.verb) is not str:
        raise ValueError("invalid command field type")
    point = raw.point
    if point is not None:
        if type(point) not in (list, tuple) or len(point) != 2:
            raise ValueError("expected a coordinate pair")
        # Negative positions are finite input. The kernel decides whether they are legal.
        point = tuple(number(v, -float("inf")) for v in point)
    if type(raw) is Tribute:
        return raw
    return Order(raw.actor, raw.verb, raw.target, point, raw.item)


def prepare(view, batch, maximum):
    """Check addressing and wire shape. Gameplay rejections come from World.issue."""
    if isinstance(batch, (dict, str, bytes)):
        raise TypeError("expected a sequence of orders")
    own = {u.id for u in view.own}
    visible = {u.id for u in view.visible if u.owner not in view.allies}
    seen = {u.id for u in view.visible}
    others = set(view.active_players) - {view.owner}
    resources = {row[0] for row in view.resources}
    livestock = {key for key, owner, live, _ in getattr(view, "livestock", ())
                 if live and owner == view.owner}
    modules = set(getattr(view, "modules", ()))
    output = []
    for raw in batch:
        if len(output) >= maximum:
            raise ValueError("command budget exceeded")
        o = parse_order(raw, livestock=livestock)
        if o.actor in livestock and o.verb not in ("move", "idle"):
            raise ValueError("livestock can only move or stop")
        if o.actor not in own and o.actor not in livestock:
            raise ValueError("actor is not in this seat's view")
        if o.verb == "attack" and o.target not in visible:
            raise ValueError("attack requires a currently visible enemy handle")
        if o.verb == "unload" and o.target and o.target not in own:
            raise ValueError("selective unload requires an own passenger")
        if o.verb == "gather" and o.target not in resources:
            raise ValueError("gather requires a known resource handle")
        if o.verb in ("finish", "board", "renew") and o.target not in own:
            raise ValueError("expected an own target")
        if o.verb in ("move", "assault", "patrol", "build") and o.point is None:
            raise ValueError(f"{o.verb} requires a point")
        if o.verb in ("train", "research", "build") and not o.item:
            raise ValueError(f"{o.verb} requires an item")
        # Module verbs address seats by public seat number and stations by local handle.
        if o.verb == "stance" and (o.target not in range(4) or o.point is not None or o.item):
            raise ValueError("stance requires a setting from 0 to 3")
        if o.verb == "resign" and (o.target not in (0, view.owner) or o.point is not None
                                   or o.item):
            raise ValueError("resign may only name this seat")
        if o.verb in ("tribute", *DIPLOMACY) and o.target not in others:
            raise ValueError(f"{o.verb} requires another active seat")
        if o.verb == "trade" and o.target not in seen and o.target not in own:
            raise ValueError("trade requires a visible station handle")
        if o.verb in ("buy", "sell", "tribute") and not o.item:
            raise ValueError(f"{o.verb} requires an item")
        # Attached modules only: without them these verbs stay plain engine rejections.
        if OWN_TARGET.get(o.verb) in modules and o.target not in own:
            raise ValueError(f"{o.verb} requires an own target")
        if o.verb == "cancel_job" and "construction" in modules and o.target < 0:
            raise ValueError("cancel_job requires a queue index")
        if o.verb == "take_relic" and "objectives" in modules and o.target <= 0:
            raise ValueError("take_relic requires a relic id")
        if o.verb == "heal" and "battlefield" in modules and o.target not in own | seen:
            raise ValueError("heal requires an own unit or a visible handle")
        output.append(o)
    return tuple(output)
