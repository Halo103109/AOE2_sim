"""Pluggable multi-builder construction, repair, cancellation, and rally points.

Pure research abstraction built on Python's standard library and existing sim/
primitives. Designed to plug into World/economy without altering core files.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from math import ceil, floor

from .combat import contact_goal, separation, travel
from .economy import _can_build, _credit, _pay, accelerator, command as economy_command
from .map import SYMBOL
from .model import Order
from .rules import FREE, RESOURCES, cost, number, producers

_DENOM_LIMIT = 1_000_000

DEFAULT_CONFIG = {
    "extra_builder_rate": 1 / 3,
    "extra_builder_rates": None,
    "cancel_refund_ratio": 1.0,
    "allow_unregistered_cancel": False,
    "repair_cost_ratio": 0.5,
    "repair_building_hp_per_s": 12.5,
    "repair_unit_speed_ratio": 0.5,
    "repair_extra_worker_rate": 0.5,
    "repair_range": 0.9,
    "repairable_groups": ["building", "ship", "siege"],
    "repair_water_units": True,
    "rally_verb": "move",
    "independent_rally": False,
}


def _fraction(value, *, minimum=0, maximum=None, name="value") -> Fraction:
    if isinstance(value, str):
        try:
            frac = Fraction(value)
        except ValueError as exc:
            raise ValueError(f"invalid rational for {name}: {value!r}") from exc
    elif isinstance(value, Fraction):
        frac = value
    else:
        number(value, minimum)
        frac = Fraction(value).limit_denominator(_DENOM_LIMIT)
    if frac < minimum or (maximum is not None and frac > maximum):
        raise ValueError(f"{name} out of range: {value!r}")
    return frac


def _uid(entity) -> int:
    return entity.id if hasattr(entity, "id") else entity


def _resolve(w, entity):
    if hasattr(entity, "id"):
        return entity if entity.id in w.units else None
    return w.units.get(entity)


@dataclass(slots=True)
class _Site:
    paid: tuple[int, int, int, int]
    total_ticks: int
    renewing: bool = False


@dataclass(slots=True)
class _BuildProgress:
    remainder: Fraction = Fraction(0)
    tick: int = -1
    workers: list[int] = field(default_factory=list)


@dataclass(slots=True)
class _RepairLedger:
    acc: list[Fraction] = field(default_factory=lambda: [Fraction(0)] * len(RESOURCES))
    paid: list[int] = field(default_factory=lambda: [0] * len(RESOURCES))
    hp_exact: Fraction | None = None
    last_hp: float = 0.0
    tick: int = -1
    workers: list[int] = field(default_factory=list)


class Construction:
    """Optional construction, repair, cancellation, and rally point subsystem."""

    # Fixed maps opt in with a fresh dictionary. Keep ordinary snapshots intact.
    wood_rallies: dict[int, tuple[int, int]] | None = None

    def __init__(self, config: dict | None = None):
        raw = {} if config is None else config
        if not isinstance(raw, dict):
            raise ValueError("config must be a dict")
        unknown = set(raw) - set(DEFAULT_CONFIG)
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        merged = {**DEFAULT_CONFIG, **raw}

        self._extra_rate = _fraction(
            merged["extra_builder_rate"], minimum=0, maximum=1, name="extra_builder_rate"
        )
        rates_raw = merged["extra_builder_rates"]
        if rates_raw is None:
            self._extra_rates: tuple[Fraction, ...] | None = None
        else:
            if not isinstance(rates_raw, (list, tuple)) or not rates_raw:
                raise ValueError("extra_builder_rates must be a non-empty list")
            self._extra_rates = tuple(
                _fraction(v, minimum=0, maximum=1, name="extra_builder_rates")
                for v in rates_raw
            )

        self._cancel_refund_ratio = _fraction(
            merged["cancel_refund_ratio"], minimum=0, maximum=1, name="cancel_refund_ratio"
        )
        if type(merged["allow_unregistered_cancel"]) is not bool:
            raise ValueError("allow_unregistered_cancel must be boolean")
        self._allow_unregistered_cancel = merged["allow_unregistered_cancel"]

        self._repair_cost_ratio = _fraction(
            merged["repair_cost_ratio"], minimum=0, name="repair_cost_ratio"
        )
        b_rate = merged["repair_building_hp_per_s"]
        if b_rate is None:
            self._repair_building_hp_per_s: Fraction | None = None
        else:
            self._repair_building_hp_per_s = _fraction(
                b_rate, minimum=0, name="repair_building_hp_per_s"
            )
            if self._repair_building_hp_per_s <= 0:
                raise ValueError("repair_building_hp_per_s must be > 0")

        self._repair_unit_speed_ratio = _fraction(
            merged["repair_unit_speed_ratio"], minimum=0, name="repair_unit_speed_ratio"
        )
        if self._repair_unit_speed_ratio <= 0:
            raise ValueError("repair_unit_speed_ratio must be > 0")

        self._repair_extra_worker_rate = _fraction(
            merged["repair_extra_worker_rate"],
            minimum=0,
            maximum=1,
            name="repair_extra_worker_rate",
        )
        self._repair_range = float(number(merged["repair_range"], 0.001))

        groups = merged["repairable_groups"]
        if not isinstance(groups, (list, tuple)) or not all(
            isinstance(g, str) and g for g in groups
        ):
            raise ValueError("repairable_groups must be a list of non-empty strings")
        self._repairable_groups = frozenset(groups)

        if type(merged["repair_water_units"]) is not bool:
            raise ValueError("repair_water_units must be boolean")
        self._repair_water_units = merged["repair_water_units"]

        rally_verb = merged["rally_verb"]
        if rally_verb not in ("move", "assault"):
            raise ValueError("rally_verb must be 'move' or 'assault'")
        self._rally_verb = rally_verb
        if type(merged["independent_rally"]) is not bool:
            raise ValueError("independent_rally must be a boolean")
        self.independent_rally = merged["independent_rally"]

        self._sites: dict[int, _Site] = {}
        self._progress: dict[int, _BuildProgress] = {}
        self._repair: dict[int, _RepairLedger] = {}
        self._rally: dict[int, tuple[float, float]] = {}

    def _is_builder(self, w, u) -> bool:
        spec = w.spec(u)
        return (
            not u.builders_needed
            and not spec.footprint
            and spec.medium == "land"
            and bool(spec.gathers)
        )

    def _is_repairable(self, spec) -> bool:
        if spec.footprint:
            return True
        if spec.group in self._repairable_groups:
            return True
        if self._repair_water_units and spec.medium == "water":
            return True
        return False

    def _produced_mediums(self, w, u) -> set[str]:
        p = w.players[u.owner]
        return {
            s.medium
            for s in p.types.values()
            if not s.footprint
            and s.name not in p.disabled
            and u.kind in producers(s, p.aliases)
        }

    def _extra_builder_efficiency(self, index: int) -> Fraction:
        """index is 0-based among additional builders on the same tick."""
        if self._extra_rates is not None:
            return self._extra_rates[min(index, len(self._extra_rates) - 1)]
        return self._extra_rate

    def _repair_hp_per_tick(self, w, spec, worker_index: int) -> Fraction:
        if spec.footprint and self._repair_building_hp_per_s is not None:
            rate = self._repair_building_hp_per_s
        else:
            secs = _fraction(max(spec.seconds, 1), minimum=1, name="seconds")
            rate = self._repair_unit_speed_ratio * Fraction(spec.hp) / secs
        per_tick = rate / Fraction(w.hz)
        if worker_index > 0:
            per_tick *= self._repair_extra_worker_rate
        return per_tick

    def register(self, w, host, paid) -> None:
        """Record actual cost paid for a newly placed foundation or field renewal."""
        unit = _resolve(w, host)
        if unit is None:
            raise ValueError("unknown construction site")
        if unit.builders_needed <= 0:
            raise ValueError("construction site must have builders_needed > 0")
        paid_cost = cost(paid)
        self._sites[unit.id] = _Site(
            paid=paid_cost,
            total_ticks=unit.builders_needed,
            renewing=bool(unit.renewing),
        )
        self._progress.pop(unit.id, None)

    def contribute(self, w, worker, host) -> int:
        """Return 0 or 1 whole tick of construction work for an arrived worker."""
        u = _resolve(w, worker)
        site = _resolve(w, host)
        if (
            u is None
            or site is None
            or u.inside
            or site.inside
            or u.owner != site.owner
            or w.players[u.owner].defeated
            or site.builders_needed <= 0
            or not _can_build(w, u, w.spec(site), site)
        ):
            return 0

        prog = self._progress.get(site.id)
        if prog is None:
            prog = _BuildProgress()
            self._progress[site.id] = prog

        if prog.tick != w.tick:
            prog.tick = w.tick
            prog.workers.clear()

        if u.id in prog.workers:
            return 0

        worker_index = len(prog.workers)
        prog.workers.append(u.id)

        if worker_index == 0:
            return 1

        eff = self._extra_builder_efficiency(worker_index - 1)
        solved = None if (api := accelerator()) is None else api.assist(prog.remainder, eff)
        if solved is not None:
            prog.remainder, whole = solved
            return whole
        prog.remainder += eff
        if prog.remainder >= 1:
            prog.remainder -= 1
            return 1
        return 0

    def working(self, w, worker, host) -> bool:
        """Whether ``contribute`` accepted ``worker`` on ``host`` during the current tick.

        True for every accepted builder, including an extra builder whose fractional share
        has not yet completed a whole tick of work. Read-only."""
        prog = self._progress.get(_uid(host))
        return prog is not None and prog.tick == w.tick and _uid(worker) in prog.workers

    def completed(self, w, host) -> None:
        """Cleanup construction tracking once a site finishes building or reseeding."""
        uid = _uid(host)
        self._sites.pop(uid, None)
        self._progress.pop(uid, None)

    def command(self, w, u, order: Order) -> str:
        """Validate and execute repair, cancel_build, rally, or cancel_job."""
        if (
            u is None
            or u.id not in w.units
            or u.inside
            or w.players[u.owner].defeated
            or order.actor != u.id
        ):
            return "unavailable"

        verb = order.verb
        if verb == "repair":
            return self._cmd_repair(w, u, order)
        if verb == "cancel_build":
            return self._cmd_cancel_build(w, u)
        if verb == "rally":
            return self._cmd_rally(w, u, order)
        if verb == "cancel_job":
            return self._cmd_cancel_job(w, u, order)
        return "unknown"

    def _cmd_repair(self, w, u, order: Order) -> str:
        if not self._is_builder(w, u):
            return "not_builder"
        other = w.units.get(order.target)
        if not other or other.inside or other.owner != u.owner or other.id == u.id:
            return "unavailable"
        if other.builders_needed:
            return "unfinished"
        spec = w.spec(other)
        if not self._is_repairable(spec):
            return "not_repairable"
        if other.hp >= spec.hp - 1e-9:
            return "full_hp"
        clean = Order(u.id, "repair", other.id)
        if u.order != clean:
            u.assign(clean)
        return ""

    def _cmd_cancel_build(self, w, u) -> str:
        spec = w.spec(u)
        if not spec.footprint:
            return "not_structure"
        if not u.builders_needed:
            return "already_finished"

        site = self._sites.get(u.id)
        if site is None:
            if not self._allow_unregistered_cancel:
                return "unregistered"
            refund = FREE
            renewing = bool(u.renewing)
        else:
            remaining = min(u.builders_needed, site.total_ticks)
            api = accelerator()
            refund = None if api is None else api.refund(
                site.paid, remaining, site.total_ticks, self._cancel_refund_ratio)
            if refund is None:
                refund = tuple(
                    min(
                        paid_i,
                        int(Fraction(paid_i * remaining, site.total_ticks) * self._cancel_refund_ratio),
                    )
                    for paid_i in site.paid
                )
            renewing = site.renewing or bool(u.renewing)

        p = w.players[u.owner]
        if any(refund):
            _credit(p, refund, "refund")

        for worker in w.units.values():
            if worker.owner == u.owner and worker.order.target == u.id and worker.order.verb in (
                "finish",
                "repair",
            ):
                worker.assign(Order(worker.id, "idle"))

        self._sites.pop(u.id, None)
        self._progress.pop(u.id, None)

        if renewing:
            u.builders_needed = 0
            u.renewing = False
        else:
            self._repair.pop(u.id, None)
            self._forget_rally(u.id)
            w.grid.remove(u.pos, spec)
            del w.units[u.id]

        w._dirty = True
        w.event(
            "build_cancelled",
            u.id,
            owner=u.owner,
            kind_name=u.kind,
            refund=refund,
            renewing=renewing,
        )
        return ""

    def _forget_rally(self, uid):
        self._rally.pop(uid, None)
        if self.wood_rallies is not None:
            self.wood_rallies.pop(uid, None)

    def _cmd_rally(self, w, u, order: Order) -> str:
        spec = w.spec(u)
        if not spec.footprint:
            return "not_structure"
        if u.builders_needed:
            return "unfinished"
        mediums = self._produced_mediums(w, u)
        if not mediums:
            return "not_producer"
        wood = None
        if self.wood_rallies is not None and order.target:
            # Like an ordinary gather order, resolve against only this seat's
            # append-only resource handles. Never look up a hidden map cell.
            known = w.players[u.owner].resources
            if (u.kind != "town_center" or type(order.target) is not int
                    or not -len(known) <= order.target < 0):
                return "unknown_resource"
            node = tuple(known.values())[-order.target-1]
            if node[1] != "wood" or node[2] != order.point or node[4] != "land":
                return "unknown_resource"
            if not node[3]:
                return "spent_site"
            wood = u.owner, node[0]
        if order.point is None:
            self._forget_rally(u.id)
            w.event("rally", u.id, owner=u.owner, point=None)
            return ""
        if not w.grid.contains(order.point):
            return "invalid_destination"
        point = (float(order.point[0]), float(order.point[1]))
        tile = w.grid.rows[floor(point[1])][floor(point[0])]
        if not any(tile == SYMBOL[m] for m in mediums):
            return "incompatible_terrain"
        if self.wood_rallies is not None:
            if wood:
                self.wood_rallies[u.id] = wood
            else:
                self.wood_rallies.pop(u.id, None)
        self._rally[u.id] = point
        w.event("rally", u.id, owner=u.owner, point=point)
        return ""

    def _cmd_cancel_job(self, w, u, order: Order) -> str:
        if u.builders_needed:
            return "unfinished"
        if not u.queue:
            return "empty"
        idx = order.target
        if type(idx) is not int or idx < 0 or idx >= len(u.queue):
            return "invalid_index"
        p = w.players[u.owner]
        job = u.queue.pop(idx)
        p.reserved -= job.pop
        if any(job.spent):
            _credit(p, job.spent, "refund")
        w.event("cancelled", u.id, item=job.item, index=idx, refund=job.spent)
        return ""

    def _finish_repair(self, w, host, moves: dict | None = None) -> None:
        """Close the active repair ledger for ``host`` and idle all same-seat repairers."""
        self._repair.pop(host.id, None)
        for worker in w.units.values():
            if (
                worker.owner == host.owner
                and worker.order.verb == "repair"
                and worker.order.target == host.id
            ):
                worker.assign(Order(worker.id, "idle"))
                if moves is not None:
                    moves.pop(worker.id, None)

    def plan(self, w, u, moves: dict) -> None:
        """Advance a worker's repair order: move into range, pay ceiling cost, heal."""
        if u.order.verb != "repair":
            return
        if u.inside or w.players[u.owner].defeated or not self._is_builder(w, u):
            u.assign(Order(u.id, "idle"))
            return

        host = w.units.get(u.order.target)
        if not host or host.inside or host.owner != u.owner or host.builders_needed:
            u.assign(Order(u.id, "idle"))
            return

        target = w.spec(host)
        if not self._is_repairable(target):
            u.assign(Order(u.id, "idle"))
            return
        if host.hp >= target.hp - 1e-9:
            host.hp = float(target.hp)
            self._finish_repair(w, host, moves)
            return

        worker_spec = w.spec(u)
        if separation(u, host, worker_spec, target) > self._repair_range + 1e-8:
            goal, radius = contact_goal(u, host, target)
            stop = max(0.0, self._repair_range - 0.1) + worker_spec.radius + radius
            travel(w, u, goal, stop, moves)
            return

        ledger = self._repair.get(host.id)
        if ledger is None:
            ledger = _RepairLedger(
                hp_exact=Fraction(host.hp).limit_denominator(_DENOM_LIMIT),
                last_hp=float(host.hp),
            )
            self._repair[host.id] = ledger
        elif ledger.hp_exact is None:
            ledger.hp_exact = Fraction(host.hp).limit_denominator(_DENOM_LIMIT)
            ledger.last_hp = float(host.hp)
        else:
            delta_ext = host.hp - ledger.last_hp
            if abs(delta_ext) > 1e-9:
                shifted = ledger.hp_exact + Fraction(delta_ext).limit_denominator(_DENOM_LIMIT)
                ledger.hp_exact = max(Fraction(0), min(Fraction(target.hp), shifted))
                ledger.last_hp = float(host.hp)

        if ledger.tick != w.tick:
            ledger.tick = w.tick
            ledger.workers.clear()

        if u.id in ledger.workers:
            return

        worker_index = len(ledger.workers)
        step_hp = self._repair_hp_per_tick(w, target, worker_index)
        if step_hp <= 0:
            ledger.workers.append(u.id)
            return

        max_hp = Fraction(target.hp)
        missing = max_hp - ledger.hp_exact
        if missing <= 0:
            host.hp = float(target.hp)
            self._finish_repair(w, host, moves)
            return

        api = accelerator()
        solved = None if api is None else api.repair(
            ledger, max_hp, step_hp, self._repair_cost_ratio, target.cost)
        if solved is not None:
            finishing, next_hp_exact, new_hp, new_acc, due = solved
        elif step_hp >= missing:
            finishing = True
            dhp = missing
            next_hp_exact = max_hp
            new_hp = float(target.hp)
        else:
            finishing = False
            dhp = step_hp
            next_hp_exact = ledger.hp_exact + dhp
            new_hp = round(float(next_hp_exact), 6)

        if solved is None:
            new_acc = [
                ledger.acc[i] + Fraction(target.cost[i]) * self._repair_cost_ratio * dhp / max_hp
                for i in range(len(RESOURCES))
            ]
            due = tuple(max(0, ceil(new_acc[i]) - ledger.paid[i]) for i in range(len(RESOURCES)))

        p = w.players[u.owner]
        paid_now = any(due)
        if paid_now and not _pay(p, due):
            w.event("repair_halted", u.id, target=host.id, reason="resources", due=due)
            u.assign(Order(u.id, "idle"))
            return

        for i in range(len(RESOURCES)):
            ledger.acc[i] = new_acc[i]
            ledger.paid[i] += due[i]
        ledger.hp_exact = next_hp_exact
        ledger.last_hp = new_hp
        ledger.workers.append(u.id)

        host.hp = new_hp
        if paid_now:
            w.event("repair_paid", u.id, owner=u.owner, worker=u.id, target=host.id, cost=due)
        if finishing:
            self._finish_repair(w, host, moves)
            w.event("repaired", host.id, owner=host.owner, worker=u.id, hp=host.hp)

    def trained(self, w, producer, unit) -> None:
        """Issue rally movement order to a newly produced unit if producer has a rally point."""
        prod_id = _uid(producer)
        point = self._rally.get(prod_id)
        if point is None:
            return
        u = _resolve(w, unit)
        if u is None or u.inside or w.players[u.owner].defeated:
            return
        spec = w.spec(u)
        if not spec.speed or spec.footprint or not w.grid.contains(point):
            return
        tile = w.grid.rows[floor(point[1])][floor(point[0])]
        if tile != SYMBOL[spec.medium]:
            return
        wood = self.wood_rallies and self.wood_rallies.get(prod_id)
        if wood and "wood" in spec.gathers:
            owner, target = wood
            current = w.players[u.owner].resources.get(target)
            if owner != u.owner or not current or current[2] != point or not current[3]:
                self._forget_rally(prod_id)
                w.event("rally_unavailable", u.id, owner=u.owner, producer=prod_id)
                return
            reason = economy_command(w, u, Order(u.id, "gather", target))
            if reason:
                w.event("rally_unavailable", u.id, owner=u.owner, producer=prod_id, reason=reason)
                return
            w.event("rallied", u.id, owner=u.owner, producer=prod_id, point=point, verb="gather", target=target)
            return
        u.assign(Order(u.id, self._rally_verb, point=point))
        w.event("rallied", u.id, owner=u.owner, producer=prod_id, point=point, verb=self._rally_verb)

    def on_death(self, w, u) -> None:
        """Clean up construction, repair, and rally state when a unit or structure dies."""
        uid = _uid(u)
        self._sites.pop(uid, None)
        self._progress.pop(uid, None)
        self._repair.pop(uid, None)
        self._forget_rally(uid)
        for other in w.units.values():
            if other.order.verb == "repair" and other.order.target == uid:
                other.assign(Order(other.id, "idle"))

    def state(self) -> dict:
        """Return a JSON-serializable snapshot of all subsystem state."""
        return {
            "config": {
                "extra_builder_rate": [self._extra_rate.numerator, self._extra_rate.denominator],
                "extra_builder_rates": (
                    None
                    if self._extra_rates is None
                    else [[r.numerator, r.denominator] for r in self._extra_rates]
                ),
                "cancel_refund_ratio": [
                    self._cancel_refund_ratio.numerator,
                    self._cancel_refund_ratio.denominator,
                ],
                "allow_unregistered_cancel": self._allow_unregistered_cancel,
                "repair_cost_ratio": [
                    self._repair_cost_ratio.numerator,
                    self._repair_cost_ratio.denominator,
                ],
                "repair_building_hp_per_s": (
                    None
                    if self._repair_building_hp_per_s is None
                    else [
                        self._repair_building_hp_per_s.numerator,
                        self._repair_building_hp_per_s.denominator,
                    ]
                ),
                "repair_unit_speed_ratio": [
                    self._repair_unit_speed_ratio.numerator,
                    self._repair_unit_speed_ratio.denominator,
                ],
                "repair_extra_worker_rate": [
                    self._repair_extra_worker_rate.numerator,
                    self._repair_extra_worker_rate.denominator,
                ],
                "repair_range": self._repair_range,
                "repairable_groups": sorted(self._repairable_groups),
                "repair_water_units": self._repair_water_units,
                "rally_verb": self._rally_verb,
                **({"independent_rally": True} if self.independent_rally else {}),
            },
            "sites": {
                str(uid): {
                    "paid": list(site.paid),
                    "total_ticks": site.total_ticks,
                    "renewing": site.renewing,
                }
                for uid, site in sorted(self._sites.items())
            },
            "progress": {
                str(uid): {
                    "remainder": [prog.remainder.numerator, prog.remainder.denominator],
                    "tick": prog.tick,
                    "workers": list(prog.workers),
                }
                for uid, prog in sorted(self._progress.items())
            },
            "repair": {
                str(uid): {
                    "acc": [[a.numerator, a.denominator] for a in ledger.acc],
                    "paid": list(ledger.paid),
                    "hp_exact": (
                        None
                        if ledger.hp_exact is None
                        else [ledger.hp_exact.numerator, ledger.hp_exact.denominator]
                    ),
                    "last_hp": ledger.last_hp,
                    "tick": ledger.tick,
                    "workers": list(ledger.workers),
                }
                for uid, ledger in sorted(self._repair.items())
            },
            **({"wood_rallies": {str(k): list(v) for k, v in sorted(self.wood_rallies.items())}}
               if self.wood_rallies else {}),
            "rally": {
                str(uid): [point[0], point[1]]
                for uid, point in sorted(self._rally.items())
            },
        }
