"""Optional per-seat command cadence, reaction delay, rate limits and execution measurement.

Wraps any ``callback(View) -> Iterable[Order]`` using only simulation ticks and ``hz``.
Disabled by default for zero behavioral change during training. Never reads referee
state, hidden enemy information, or wall-clock time.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from math import ceil, hypot

from .model import Order, Tribute, View
from .relations import DIPLOMACY, GATES
from .rules import integer, number
from .session.orders import prepare as prepare_orders
from .systems import (
    CONSTRUCTION_VERBS,
    EXCHANGE_VERBS,
    HEAL,
    OBJECTIVE_VERBS,
    RELATION_VERBS,
    RESIGN,
)

BASE_PERSISTENT_VERBS = frozenset({
    "idle", "guard", "move", "assault", "attack", "gather", "finish", "board",
})
BASE_ONE_SHOT_VERBS = frozenset({"train", "research", "cancel", "build", "renew", "unload"})
BASE_VERBS = BASE_PERSISTENT_VERBS | BASE_ONE_SHOT_VERBS

SYSTEM_MODULE_VERBS = {
    "endgame": frozenset((RESIGN,)),
    "exchange": frozenset(EXCHANGE_VERBS),
    "relations": frozenset(RELATION_VERBS),
    "construction": CONSTRUCTION_VERBS,
    "objectives": OBJECTIVE_VERBS,
    "battlefield": frozenset((HEAL,)),
    "harvest": frozenset(),
    "livestock": frozenset(),
    "wildlife": frozenset(),
    "arrival": frozenset(),
    "navigation": frozenset(),
    "incoming": frozenset(),
    "fortifications": frozenset(),
    "posture": frozenset(("stance", "patrol")),
    "building_guard": frozenset(),
    "shelter": frozenset(("hold_inside", "return_work")),
    "aid": frozenset(),
    "timing": frozenset(),
    "auras": frozenset(),
    "projectiles": frozenset(),
    "volley": frozenset(),
    "bursts": frozenset(),
}
SYSTEM_PERSISTENT_VERBS = frozenset({"repair", "trade", "patrol", HEAL}) | OBJECTIVE_VERBS
ATOMIC_SYSTEM_VERBS = frozenset({"buy", "sell", "tribute", "rally", "stance", "cancel_build", "cancel_job"})
DEFERRED_SYSTEM_VERBS = frozenset((RESIGN,)) | frozenset(RELATION_VERBS)
SYSTEM_ONE_SHOT_VERBS = ATOMIC_SYSTEM_VERBS | DEFERRED_SYSTEM_VERBS
SYSTEM_VERBS = SYSTEM_PERSISTENT_VERBS | SYSTEM_ONE_SHOT_VERBS

PERSISTENT_VERBS = BASE_PERSISTENT_VERBS | SYSTEM_PERSISTENT_VERBS
QUEUEABLE_VERBS = frozenset({"train", "research", "cancel", "cancel_job", "buy", "sell", "tribute"})
ONE_SHOT_VERBS = BASE_ONE_SHOT_VERBS | SYSTEM_ONE_SHOT_VERBS
ALL_VERBS = PERSISTENT_VERBS | ONE_SHOT_VERBS

UNITS = {
    "time": "game_seconds",
    "rate": "orders_per_game_minute",
    "tick": "simulation_ticks",
}


def _ticks(seconds: float, hz: int) -> int:
    if seconds <= 0:
        return 0
    return max(1, ceil(seconds * hz - 1e-10))


def _peak_in_window(ticks: list[int], window_ticks: int) -> int:
    if not ticks:
        return 0
    best = 0
    left = 0
    for right, t in enumerate(ticks):
        while t - ticks[left] >= window_ticks:
            left += 1
        span = right - left + 1
        if span > best:
            best = span
    return best


def _normalize_order(raw) -> Order:
    if isinstance(raw, dict):
        try:
            raw = (Tribute if "amount" in raw else Order)(**raw)
        except TypeError as exc:
            raise ValueError("unknown or missing command field") from exc
    if type(raw) not in (Order, Tribute):
        raise TypeError("expected an Order or an order mapping")
    integer(raw.actor, 1)
    if type(raw.target) is not int or type(raw.item) is not str or type(raw.verb) is not str:
        raise ValueError("invalid command field type")
    point = raw.point
    if point is not None:
        if type(point) not in (list, tuple) or len(point) != 2:
            raise ValueError("expected a coordinate pair")
        point = tuple(number(v, -float("inf")) for v in point)
    if type(raw) is Tribute:
        return raw
    return Order(raw.actor, raw.verb, raw.target, point, raw.item)


@dataclass(frozen=True, slots=True)
class CadenceConfig:
    """Per-seat cadence and delay settings. All durations are in game seconds.

    Leave ``enabled=None`` (default) to stay disabled when no limits are given, and
    auto-enable as soon as any timing or rate limit is configured. Set ``enabled=False``
    to force transparent pass-through while keeping limit values on the config object.
    """

    enabled: bool | None = None
    min_decision_interval_s: float = 0.0
    reaction_delay_s: float = 0.0
    burst_limit: int | None = None
    burst_window_s: float | None = None
    orders_per_minute: int | None = None
    order_ttl_s: float | None = None
    overflow: str = "drop"

    def __post_init__(self):
        if self.enabled is not None and type(self.enabled) is not bool:
            raise ValueError("enabled must be a boolean or None")
        number(self.min_decision_interval_s, 0)
        number(self.reaction_delay_s, 0)
        if (self.burst_limit is None) != (self.burst_window_s is None):
            raise ValueError("burst_limit and burst_window_s must be set together")
        if self.burst_limit is not None:
            integer(self.burst_limit, 0)
            if number(self.burst_window_s, 0) <= 0:
                raise ValueError("burst_window_s must be positive")
        if self.orders_per_minute is not None:
            integer(self.orders_per_minute, 0)
        if self.order_ttl_s is not None:
            number(self.order_ttl_s, 0)
            if self.order_ttl_s < self.reaction_delay_s:
                raise ValueError("order_ttl_s cannot be shorter than reaction_delay_s")
        if self.overflow not in ("drop", "defer"):
            raise ValueError("overflow must be 'drop' or 'defer'")
        if self.enabled is None:
            active = (
                self.min_decision_interval_s > 0
                or self.reaction_delay_s > 0
                or self.burst_limit is not None
                or self.orders_per_minute is not None
                or self.order_ttl_s is not None
            )
            object.__setattr__(self, "enabled", active)


UNLIMITED = CadenceConfig()


@dataclass(frozen=True, slots=True)
class PendingOrder:
    """Read-only snapshot of an order waiting in the per-seat delay queue."""

    order: Order
    enqueued_tick: int
    due_tick: int
    expires_tick: int | None = None


@dataclass(slots=True)
class _Track:
    """Per-order state for receipt and View-observed execution reconciliation."""

    order: Order
    enqueued_tick: int
    dispatched_tick: int
    duplicate: bool
    prev_pos: tuple[float, float]
    prev_order: Order
    prev_ready: int
    prev_queue: tuple[str, ...]
    prev_cargo: int
    prev_cargo_kind: str
    prev_capacity_used: int
    conflict: bool = False
    prev_own_ids: frozenset[int] | None = None
    prev_target_hp: float | None = None
    prev_target_finished: bool | None = None
    prev_route: tuple[int, str, int] | None = None
    prev_carried: int = 0
    prev_relation_end: int | None = None
    verdict: str = "pending"  # "pending", "accepted", "rejected"
    started: bool = False


def _allowed_verbs(view: View) -> frozenset[str]:
    modules = getattr(view, "modules", ())
    if not modules:
        return BASE_VERBS
    allowed = set(BASE_VERBS)
    for name in modules:
        allowed.update(SYSTEM_MODULE_VERBS.get(name, ()))
    return frozenset(allowed)


def _known_relics(view: View) -> dict[int, object]:
    objectives = getattr(view, "objectives", None)
    if objectives is None:
        return {}
    known = {r.id: r for r in objectives.relic_memory}
    for r in objectives.relics:
        known[r.id] = r
    return known


def _channel(order: Order) -> tuple[int, bool]:
    return order.actor, order.verb == "stance"


def _prepare_reason(order: Order) -> str:
    verb = order.verb
    if verb in ("move", "assault", "patrol", "build") and order.point is None:
        return "missing_point"
    if verb in ("train", "research", "build", "buy", "sell", "tribute") and not order.item:
        return "missing_item"
    if verb in ("attack", "trade", HEAL):
        return "target_not_visible"
    if verb == "gather":
        return "resource_missing"
    if verb in ("finish", "board", "renew", "repair", "store_relic"):
        return "target_missing"
    if verb == RESIGN:
        return "invalid_resign"
    if verb in ("tribute", *DIPLOMACY):
        return "target_not_active"
    if verb == "cancel_job":
        return "invalid_queue_index"
    if verb == "take_relic":
        return "relic_missing"
    return "invalid_order"


def _validate_in_view(order: Order, view: View, own_by_id: dict,
                      resources_by_id: dict, queued_techs: set,
                      active_others: set, allowed_verbs: frozenset[str],
                      known_relics: dict) -> str:
    """Validate an order strictly against the seat's public View. Empty string means legal."""
    if order.verb not in allowed_verbs:
        return "unknown_verb"
    actor = own_by_id.get(order.actor)
    if actor is None:
        return "actor_missing"
    if actor.inside:
        return "actor_inside"
    try:
        prepare_orders(view, (order,), 1)
    except (TypeError, ValueError):
        return _prepare_reason(order)

    verb = order.verb
    if verb == "gather":
        node = resources_by_id.get(order.target)
        if node is None:
            return "resource_missing"
        if node[3] <= 0:
            return "resource_depleted"
    elif verb == "finish":
        target = own_by_id.get(order.target)
        if target is None or target.id == actor.id:
            return "target_missing"
        if target.finished:
            return "target_finished"
    elif verb == "board":
        target = own_by_id.get(order.target)
        if target is None or target.id == actor.id:
            return "target_missing"
        if not target.finished:
            return "target_unfinished"
    elif verb == "renew":
        target = own_by_id.get(order.target)
        if target is None or not target.finished or not target.resource_id:
            return "target_not_renewable"
        node = resources_by_id.get(target.resource_id)
        if node is not None and node[3] > 0:
            return "resource_not_spent"
    elif verb == "research":
        if order.item in view.techs or order.item in queued_techs:
            return "duplicate_tech"
    elif verb == "cancel":
        if not actor.queue:
            return "empty_queue"
    elif verb == "unload":
        if order.target and (order.target not in own_by_id or own_by_id[order.target].inside != actor.id):
            return "passenger_unavailable"
        if actor.capacity_used <= 0:
            return "empty_carrier"
    elif verb == RESIGN:
        if getattr(view, "resign_pending", False):
            return "resign_pending"
    elif verb in ("repair", "store_relic"):
        target = own_by_id.get(order.target)
        if target is None:
            return "target_missing"
        if target.inside:
            return "target_inside"
    elif verb == "cancel_build":
        if actor.finished:
            return "target_finished"
    elif verb == "cancel_job":
        if not actor.queue:
            return "empty_queue"
        if order.target >= len(actor.queue):
            return "invalid_queue_index"
    elif verb in ("gate_allow", "gate_revoke"):
        if order.target not in active_others:
            return "target_not_active"
    elif verb == "take_relic":
        if getattr(view, "objectives", None) is not None:
            relic = known_relics.get(order.target)
            if relic is None:
                return "relic_missing"
            if relic.state != "ground":
                return "relic_unavailable"
    elif verb == HEAL:
        target = own_by_id.get(order.target)
        if target is not None and target.inside:
            return "target_inside"
    return ""


def _order_started_in_view(track: _Track, view: View, own_by_id: dict,
                           visible_by_id: dict) -> bool:
    """Check whether a dispatched order shows observable execution progress in View."""
    order = track.order
    verb = order.verb
    actor = own_by_id.get(order.actor)
    if verb in ("train", "research"):
        if verb == "research" and order.item in view.techs:
            return True
        prev_count = track.prev_queue.count(order.item)
        now_count = actor.queue.count(order.item) if actor is not None else 0
        spawned = (
            sum(1 for u in view.own if u.id not in track.prev_own_ids and u.kind == order.item)
            if verb == "train" and track.prev_own_ids is not None
            else 0
        )
        if now_count + spawned > prev_count:
            return True
        if actor is not None and len(actor.queue) > len(track.prev_queue):
            return True
        return False
    if verb == "cancel":
        return actor is not None and len(actor.queue) < len(track.prev_queue)
    if verb == "build":
        if actor is not None and actor.order.verb == "finish" and track.prev_own_ids is not None:
            if actor.order.target not in track.prev_own_ids:
                return True
        if track.prev_own_ids is not None:
            return any(u.id not in track.prev_own_ids and u.kind == order.item for u in view.own)
        return False
    if verb == "renew":
        target = own_by_id.get(order.target)
        if actor is not None and actor.order == Order(order.actor, "finish", order.target):
            return True
        if target is not None and track.prev_target_finished and not target.finished:
            return True
        return False
    if verb == "unload":
        return actor is not None and actor.capacity_used < track.prev_capacity_used
    if actor is None:
        return False
    moved = actor.pos != track.prev_pos
    fired = actor.ready > track.prev_ready
    if verb == "move":
        if moved:
            return True
        return (
            actor.order == Order(actor.id, "idle")
            and order.point is not None
            and hypot(actor.pos[0] - order.point[0], actor.pos[1] - order.point[1]) <= 1e-4
        )
    if verb == "assault":
        if moved or fired:
            return True
        return (
            actor.order == Order(actor.id, "guard")
            and order.point is not None
            and hypot(actor.pos[0] - order.point[0], actor.pos[1] - order.point[1]) <= 1e-4
        )
    if verb in ("attack", "patrol"):
        return moved or fired
    if verb == "gather":
        return moved or actor.cargo != track.prev_cargo or actor.cargo_kind != track.prev_cargo_kind
    if verb == "finish":
        if moved:
            return True
        target = own_by_id.get(order.target)
        if target is not None:
            if track.prev_target_hp is not None and target.hp > track.prev_target_hp + 1e-9:
                return True
            if track.prev_target_finished is False and target.finished:
                return True
        return False
    if verb == "board":
        return moved or actor.inside == order.target
    if verb == "repair":
        if moved:
            return True
        target = own_by_id.get(order.target)
        return (
            target is not None
            and track.prev_target_hp is not None
            and target.hp > track.prev_target_hp + 1e-9
        )
    if verb == "trade":
        if moved:
            return True
        route = next(
            (r for r in getattr(view, "routes", ()) if r[0] == actor.id and r[1] == order.target),
            None,
        )
        if route is None:
            return False
        _, _, phase, cargo = route
        if phase == "back" or cargo > 0:
            return True
        return bool(track.prev_route and track.prev_route[1] == "back" and phase == "out")
    if verb == HEAL:
        if moved:
            return True
        target = own_by_id.get(order.target) or visible_by_id.get(order.target)
        return (
            target is not None
            and track.prev_target_hp is not None
            and target.hp > track.prev_target_hp + 1e-9
        )
    if verb == "take_relic":
        if moved:
            return True
        objectives = getattr(view, "objectives", None)
        return objectives is not None and (actor.id, order.target) in objectives.own_carried
    if verb == "store_relic":
        if moved:
            return True
        objectives = getattr(view, "objectives", None)
        if objectives is not None and track.prev_carried:
            stored = dict(objectives.own_stored).get(order.target, ())
            return track.prev_carried in stored
        return False
    if verb == "drop_relic":
        if moved:
            return True
        objectives = getattr(view, "objectives", None)
        if objectives is not None and track.prev_carried:
            return dict(objectives.own_carried).get(actor.id) != track.prev_carried
        return False
    if verb in ("idle", "guard"):
        return actor.order == order and track.prev_order != order
    return False


def _deferred_system_started(track: _Track, view: View, own_by_id: dict) -> bool:
    """Confirm whether an already-accepted deferred system order committed in View."""
    order = track.order
    verb = order.verb
    if verb == RESIGN:
        return bool(getattr(view, "resign_pending", False) or view.owner not in view.active_players)
    rel = getattr(view, "relations", None)
    if rel is None:
        return False
    if verb in GATES:
        gate = next((row for row in rel.gates if row[0] == order.actor), None)
        if gate is None:
            return False
        _, locked, allowed = gate
        if verb == "gate_lock":
            return locked
        if verb == "gate_unlock":
            return not locked
        if verb == "gate_allow":
            return order.target in allowed
        return order.target not in allowed
    actor = own_by_id.get(order.actor)
    if actor is None:
        return False
    target = order.target
    if verb == "offer_alliance":
        return any(p == target and k == "alliance" for p, k, _ in rel.outgoing)
    if verb == "offer_truce":
        return any(p == target and k == "truce" for p, k, _ in rel.outgoing)
    if verb == "accept_alliance":
        return target in rel.alliances
    if verb == "accept_truce":
        return any(p == target for p, _ in rel.truces)
    if verb == "break_alliance":
        return target in view.active_players and target not in rel.alliances
    if verb == "break_truce":
        return (
            target in view.active_players
            and track.prev_relation_end is not None
            and track.prev_relation_end > view.tick
            and not any(p == target for p, _ in rel.truces)
        )
    if verb == "withdraw_offer":
        return (
            target in view.active_players
            and track.prev_relation_end is not None
            and track.prev_relation_end > view.tick
            and not any(p == target for p, _, _ in rel.outgoing)
        )
    if verb == "decline_offer":
        return (
            target in view.active_players
            and track.prev_relation_end is not None
            and track.prev_relation_end > view.tick
            and not any(p == target for p, _, _ in rel.incoming)
        )
    return False


class CadencePolicy:
    """Deepcopyable per-seat wrapper enforcing cadence, reaction delay and rate limits."""

    def __init__(self, policy, config: CadenceConfig | None = None):
        if not callable(policy):
            raise TypeError("policy must be callable")
        if config is None:
            config = UNLIMITED
        elif not isinstance(config, CadenceConfig):
            raise TypeError("config must be a CadenceConfig or None")
        self._policy = policy
        self._config = config
        self._seat: int | None = None
        self._hz: int | None = None
        self._first_tick: int | None = None
        self._last_tick: int | None = None
        self._last_decision_tick: int | None = None
        self._queue: list[PendingOrder] = []
        self._dispatch_ticks: list[int] = []
        self._in_flight: list[_Track] = []
        self._last_batch: list[_Track] = []
        self._last_batch_receipts_recorded: bool = True

        self._calls = 0
        self._decisions = 0
        self._skipped_decisions = 0
        self._submitted = 0
        self._dispatched = 0
        self._effective = 0
        self._duplicates = 0
        self._conflicts = 0
        self._dropped_invalid = 0
        self._expired = 0
        self._cancelled = 0
        self._rate_limited = 0
        self._dropped_by_reason: Counter[str] = Counter()

        self._accepted = 0
        self._accepted_duplicates = 0
        self._rejected = 0
        self._rejected_by_reason: Counter[str] = Counter()
        self._started = 0
        self._unresolved = 0

        self._peak_minute = 0
        self._peak_burst = 0
        self._delay_ticks_sum = 0
        self._delay_ticks_max = 0
        self._delay_samples = 0

    @property
    def config(self) -> CadenceConfig:
        return self._config

    @property
    def policy(self):
        return self._policy

    @property
    def seat(self) -> int | None:
        return self._seat

    @property
    def hz(self) -> int | None:
        return self._hz

    @property
    def pending(self) -> tuple[PendingOrder, ...]:
        return tuple(self._queue)

    def cancel_pending(self, actor: int | None = None) -> int:
        """Cancel all queued delayed orders, or only those for ``actor``."""
        if actor is not None:
            integer(actor, 1)
        if not self._queue:
            return 0
        if actor is None:
            count = len(self._queue)
            self._queue.clear()
        else:
            kept = [entry for entry in self._queue if entry.order.actor != actor]
            count = len(self._queue) - len(kept)
            self._queue = kept
        if count:
            self._cancelled += count
            self._dropped_by_reason["cancelled"] += count
        return count

    def record_receipts(self, receipts, *, view: View | None = None) -> None:
        """Ingest engine receipts (e.g. from ``Session.receipts(seat)``) for the last batch."""
        items = tuple(receipts)
        if self._last_batch_receipts_recorded:
            if not items and not self._last_batch:
                if view is not None:
                    self._reconcile_in_flight(view)
                return
            raise ValueError("receipts for the last dispatched batch were already recorded")
        if len(items) != len(self._last_batch):
            raise ValueError(
                f"expected {len(self._last_batch)} receipts, got {len(items)}"
            )
        for receipt, track in zip(items, self._last_batch, strict=True):
            if (receipt.actor, receipt.verb) != (track.order.actor, track.order.verb):
                raise ValueError("receipt does not match dispatched order")
            if receipt.accepted:
                track.verdict = "accepted"
                if track.duplicate:
                    self._accepted_duplicates += 1
                else:
                    self._accepted += 1
                    if track.order.verb in ATOMIC_SYSTEM_VERBS and not track.started:
                        track.started = True
                        self._started += 1
            else:
                track.verdict = "rejected"
                self._rejected += 1
                self._rejected_by_reason[receipt.reason or "rejected"] += 1
        self._in_flight = [
            t for t in self._in_flight
            if not t.duplicate and t.verdict != "rejected" and not t.started
        ]
        self._last_batch_receipts_recorded = True
        if view is not None:
            self._reconcile_in_flight(view)

    def _reconcile_in_flight(self, view: View) -> None:
        if not self._in_flight:
            return
        own_by_id = {u.id: u for u in view.own}
        visible_by_id = {c.id: c for c in view.visible}
        still_waiting: list[_Track] = []
        for track in self._in_flight:
            if track.duplicate or track.verdict == "rejected" or track.started:
                continue
            if track.conflict and track.verdict == "pending":
                track.verdict = "rejected"
                self._rejected += 1
                self._rejected_by_reason["conflict"] += 1
                continue
            verb = track.order.verb
            if verb in ATOMIC_SYSTEM_VERBS:
                if track.verdict == "accepted":
                    track.started = True
                    self._started += 1
                else:
                    self._unresolved += 1
                continue
            if verb in DEFERRED_SYSTEM_VERBS:
                if track.verdict == "accepted":
                    if _deferred_system_started(track, view, own_by_id):
                        track.started = True
                        self._started += 1
                else:
                    self._unresolved += 1
                continue
            if _order_started_in_view(track, view, own_by_id, visible_by_id):
                if track.verdict == "pending":
                    track.verdict = "accepted"
                    self._accepted += 1
                track.started = True
                self._started += 1
                continue
            actor = own_by_id.get(track.order.actor)
            if track.verdict == "pending":
                if verb in BASE_ONE_SHOT_VERBS:
                    track.verdict = "rejected"
                    self._rejected += 1
                    self._rejected_by_reason["unconfirmed"] += 1
                elif actor is None:
                    self._unresolved += 1
                elif actor.order == track.order:
                    track.verdict = "accepted"
                    self._accepted += 1
                    still_waiting.append(track)
                elif verb in SYSTEM_PERSISTENT_VERBS:
                    self._unresolved += 1
                else:
                    track.verdict = "rejected"
                    self._rejected += 1
                    self._rejected_by_reason["unconfirmed"] += 1
            else:
                # Verdict is already accepted, waiting for observable execution progress.
                if actor is not None and actor.order == track.order:
                    still_waiting.append(track)
        self._in_flight = still_waiting

    def _make_track(self, order: Order, enqueued_tick: int, dispatched_tick: int,
                    duplicate: bool, view: View, own_by_id: dict,
                    *, conflict: bool = False) -> _Track:
        actor = own_by_id.get(order.actor)
        prev_pos = actor.pos if actor is not None else (0.0, 0.0)
        prev_order = actor.order if actor is not None else Order(order.actor, "idle")
        prev_ready = actor.ready if actor is not None else 0
        prev_queue = actor.queue if actor is not None else ()
        prev_cargo = actor.cargo if actor is not None else 0
        prev_cargo_kind = actor.cargo_kind if actor is not None else ""
        prev_cap = actor.capacity_used if actor is not None else 0
        prev_own_ids = (
            frozenset(own_by_id) if order.verb in ("build", "train") else None
        )
        target = None
        if order.verb in ("finish", "renew", "repair"):
            target = own_by_id.get(order.target)
        elif order.verb == HEAL:
            target = own_by_id.get(order.target) or next(
                (c for c in view.visible if c.id == order.target), None
            )
        prev_route = None
        if order.verb == "trade":
            row = next(
                (r for r in getattr(view, "routes", ()) if r[0] == order.actor),
                None,
            )
            if row is not None:
                prev_route = (row[1], row[2], row[3])
        prev_carried = 0
        if order.verb in ("store_relic", "drop_relic"):
            objectives = getattr(view, "objectives", None)
            if objectives is not None:
                prev_carried = dict(objectives.own_carried).get(order.actor, 0)
        prev_relation_end = None
        rel = getattr(view, "relations", None)
        if rel is not None:
            if order.verb == "break_truce":
                prev_relation_end = next(
                    (end for peer, end in rel.truces if peer == order.target), None
                )
            elif order.verb == "withdraw_offer":
                prev_relation_end = next(
                    (end for peer, _, end in rel.outgoing if peer == order.target), None
                )
            elif order.verb == "decline_offer":
                prev_relation_end = next(
                    (end for peer, _, end in rel.incoming if peer == order.target), None
                )
        return _Track(
            order=order,
            enqueued_tick=enqueued_tick,
            dispatched_tick=dispatched_tick,
            duplicate=duplicate,
            prev_pos=prev_pos,
            prev_order=prev_order,
            prev_ready=prev_ready,
            prev_queue=prev_queue,
            prev_cargo=prev_cargo,
            prev_cargo_kind=prev_cargo_kind,
            prev_capacity_used=prev_cap,
            conflict=conflict,
            prev_own_ids=prev_own_ids,
            prev_target_hp=target.hp if target is not None else None,
            prev_target_finished=target.finished if target is not None else None,
            prev_route=prev_route,
            prev_carried=prev_carried,
            prev_relation_end=prev_relation_end,
        )

    def _window_ticks(self, hz: int) -> tuple[int, int | None]:
        minute_ticks = 60 * hz
        burst_ticks = (
            _ticks(self._config.burst_window_s, hz)
            if self._config.burst_window_s is not None
            else None
        )
        return minute_ticks, burst_ticks

    def _prune_dispatch_ticks(self, tick: int, minute_ticks: int, burst_ticks: int | None) -> None:
        keep = max(minute_ticks, burst_ticks or 0)
        while self._dispatch_ticks and tick - self._dispatch_ticks[0] >= keep:
            self._dispatch_ticks.pop(0)

    def _record_effective_dispatch(self, tick: int, enqueued_tick: int,
                                   minute_ticks: int, burst_ticks: int | None) -> None:
        self._dispatch_ticks.append(tick)
        self._prune_dispatch_ticks(tick, minute_ticks, burst_ticks)
        in_minute = sum(1 for t in self._dispatch_ticks if tick - t < minute_ticks)
        if in_minute > self._peak_minute:
            self._peak_minute = in_minute
        if burst_ticks is not None:
            in_burst = sum(1 for t in self._dispatch_ticks if tick - t < burst_ticks)
            if in_burst > self._peak_burst:
                self._peak_burst = in_burst
        lag = tick - enqueued_tick
        self._delay_ticks_sum += lag
        if lag > self._delay_ticks_max:
            self._delay_ticks_max = lag
        self._delay_samples += 1

    def _rate_limit_reason(self, tick: int, minute_ticks: int, burst_ticks: int | None) -> str:
        self._prune_dispatch_ticks(tick, minute_ticks, burst_ticks)
        if self._config.burst_limit is not None and burst_ticks is not None:
            in_burst = sum(1 for t in self._dispatch_ticks if tick - t < burst_ticks)
            if in_burst >= self._config.burst_limit:
                return "burst_limit"
        if self._config.orders_per_minute is not None:
            in_minute = sum(1 for t in self._dispatch_ticks if tick - t < minute_ticks)
            if in_minute >= self._config.orders_per_minute:
                return "orders_per_minute"
        return ""

    def _bind_and_validate_view(self, view: View) -> None:
        if not isinstance(view, View):
            raise TypeError("expected a sim.model.View")
        integer(view.owner, 1)
        integer(view.hz, 1)
        integer(view.tick, 0)
        if self._seat is None:
            self._seat = view.owner
            self._hz = view.hz
            self._first_tick = view.tick
        else:
            if view.owner != self._seat:
                raise ValueError(
                    f"cadence wrapper is bound to seat {self._seat}, got seat {view.owner}"
                )
            if view.hz != self._hz:
                raise ValueError(
                    f"cadence wrapper is bound to hz={self._hz}, got hz={view.hz}"
                )
            if view.tick <= self._last_tick:
                raise ValueError(
                    f"view tick must strictly advance ({view.tick} <= {self._last_tick})"
                )
        self._last_tick = view.tick
        self._calls += 1

    def __call__(self, view: View) -> tuple[Order, ...]:
        self._bind_and_validate_view(view)
        self._reconcile_in_flight(view)
        own_by_id = {u.id: u for u in view.own}
        minute_ticks, burst_ticks = self._window_ticks(view.hz)

        if not self._config.enabled:
            self._decisions += 1
            self._last_decision_tick = view.tick
            raw = tuple(self._policy(view))
            self._submitted += len(raw)
            self._dispatched += len(raw)
            parsed = []
            for item in raw:
                try:
                    parsed.append(_normalize_order(item))
                except (TypeError, ValueError):
                    parsed.append(None)
            actor_counts = Counter(_channel(o) for o in parsed if o is not None)
            batch_tracks: list[_Track] = []
            for o in parsed:
                if o is None:
                    continue
                is_conflict = actor_counts[_channel(o)] > 1
                actor = own_by_id.get(o.actor)
                is_dup = (
                    not is_conflict
                    and o.verb in PERSISTENT_VERBS
                    and actor is not None
                    and actor.order == o
                )
                if is_conflict:
                    self._conflicts += 1
                elif is_dup:
                    self._duplicates += 1
                else:
                    self._effective += 1
                    self._record_effective_dispatch(view.tick, view.tick, minute_ticks, burst_ticks)
                track = self._make_track(
                    o, view.tick, view.tick, is_dup, view, own_by_id, conflict=is_conflict
                )
                batch_tracks.append(track)
                if not is_dup:
                    self._in_flight = [
                        t for t in self._in_flight
                        if not (t.order.actor == o.actor and t.dispatched_tick < view.tick)
                    ]
                    self._in_flight.append(track)
            self._last_batch = batch_tracks
            self._last_batch_receipts_recorded = not batch_tracks
            return raw

        resources_by_id = {row[0]: row for row in view.resources}
        queued_techs = {item for u in view.own for item in u.queue}
        active_others = set(view.active_players) - {view.owner}
        allowed_verbs = _allowed_verbs(view)
        known_relics = _known_relics(view)

        # 1. Clean expired, illegal/vanished-target, or now-redundant queued orders.
        cleaned: list[PendingOrder] = []
        for entry in self._queue:
            if entry.expires_tick is not None and view.tick > entry.expires_tick:
                self._expired += 1
                self._dropped_by_reason["expired"] += 1
                continue
            bad = _validate_in_view(
                entry.order, view, own_by_id, resources_by_id, queued_techs,
                active_others, allowed_verbs, known_relics,
            )
            if bad:
                self._dropped_invalid += 1
                self._dropped_by_reason[bad] += 1
                continue
            if entry.order.verb in PERSISTENT_VERBS and own_by_id[entry.order.actor].order == entry.order:
                self._duplicates += 1
                self._dropped_by_reason["duplicate"] += 1
                continue
            cleaned.append(entry)
        self._queue = cleaned

        emitted: list[Order] = []
        emitted_tracks: list[_Track] = []
        emitted_actors: set[tuple[int, bool]] = set()

        def dispatch_due() -> None:
            remaining: list[PendingOrder] = []
            for entry in self._queue:
                if entry.due_tick > view.tick:
                    remaining.append(entry)
                    continue
                if _channel(entry.order) in emitted_actors:
                    # A stance can accompany a path or target change.
                    remaining.append(entry)
                    continue
                reason = self._rate_limit_reason(view.tick, minute_ticks, burst_ticks)
                if reason:
                    if self._config.overflow == "defer":
                        remaining.append(entry)
                    else:
                        self._rate_limited += 1
                        self._dropped_by_reason[reason] += 1
                    continue
                order = entry.order
                emitted.append(order)
                emitted_actors.add(_channel(order))
                self._dispatched += 1
                self._effective += 1
                self._record_effective_dispatch(
                    view.tick, entry.enqueued_tick, minute_ticks, burst_ticks
                )
                track = self._make_track(
                    order, entry.enqueued_tick, view.tick, False, view, own_by_id
                )
                emitted_tracks.append(track)
                self._in_flight = [t for t in self._in_flight if _channel(t.order) != _channel(order)]
                self._in_flight.append(track)
            self._queue = remaining

        # 2. Dispatch previously queued orders that are already due at this tick.
        dispatch_due()

        # 3. Consult wrapped policy only when min_decision_interval_s has elapsed.
        interval_ticks = _ticks(self._config.min_decision_interval_s, view.hz)
        can_decide = (
            self._last_decision_tick is None
            or (view.tick - self._last_decision_tick) >= interval_ticks
        )
        if not can_decide:
            self._skipped_decisions += 1
        else:
            self._last_decision_tick = view.tick
            self._decisions += 1
            raw = tuple(self._policy(view))
            self._submitted += len(raw)
            parsed = [_normalize_order(item) for item in raw]
            actor_counts = Counter(_channel(o) for o in parsed)
            delay_ticks = _ticks(self._config.reaction_delay_s, view.hz)
            ttl_ticks = (
                _ticks(self._config.order_ttl_s, view.hz)
                if self._config.order_ttl_s is not None
                else None
            )
            due_tick = view.tick + delay_ticks
            expires_tick = (
                max(due_tick, view.tick + ttl_ticks) if ttl_ticks is not None else None
            )

            for order in parsed:
                if actor_counts[_channel(order)] > 1:
                    self._conflicts += 1
                    self._dropped_by_reason["conflict"] += 1
                    continue
                bad = _validate_in_view(
                    order, view, own_by_id, resources_by_id, queued_techs,
                    active_others, allowed_verbs, known_relics,
                )
                if bad:
                    self._dropped_invalid += 1
                    self._dropped_by_reason[bad] += 1
                    continue
                if order.verb == "research":
                    if any(
                        e.order.verb == "research" and e.order.item == order.item
                        for e in self._queue
                    ) or any(o.verb == "research" and o.item == order.item for o in emitted):
                        self._duplicates += 1
                        self._dropped_by_reason["duplicate"] += 1
                        continue
                    self._queue.append(PendingOrder(order, view.tick, due_tick, expires_tick))
                    continue
                if order.verb == RESIGN:
                    if any(e.order.verb == RESIGN for e in self._queue) or any(
                        o.verb == RESIGN for o in emitted
                    ):
                        self._duplicates += 1
                        self._dropped_by_reason["duplicate"] += 1
                        continue
                if order.verb in QUEUEABLE_VERBS:
                    self._queue.append(PendingOrder(order, view.tick, due_tick, expires_tick))
                    continue

                # Replacement / persistent intent for this actor.
                if order.verb in PERSISTENT_VERBS and any(o == order for o in emitted):
                    self._duplicates += 1
                    self._dropped_by_reason["duplicate"] += 1
                    continue
                existing = [
                    e for e in self._queue
                    if _channel(e.order) == _channel(order) and e.order.verb not in QUEUEABLE_VERBS
                ]
                if any(e.order == order for e in existing):
                    self._duplicates += 1
                    self._dropped_by_reason["duplicate"] += 1
                    continue
                if existing:
                    self._queue = [
                        e for e in self._queue
                        if not (_channel(e.order) == _channel(order) and e.order.verb not in QUEUEABLE_VERBS)
                    ]
                    self._cancelled += len(existing)
                    self._dropped_by_reason["superseded"] += len(existing)
                    if order.verb in PERSISTENT_VERBS and own_by_id[order.actor].order == order:
                        # Cancelling the pending change already leaves the actor on this order.
                        continue
                elif order.verb in PERSISTENT_VERBS and own_by_id[order.actor].order == order:
                    self._duplicates += 1
                    self._dropped_by_reason["duplicate"] += 1
                    continue
                self._queue.append(PendingOrder(order, view.tick, due_tick, expires_tick))

        # 4. Dispatch any newly enqueued immediate orders (e.g. reaction_delay_s == 0).
        dispatch_due()

        self._last_batch = emitted_tracks
        self._last_batch_receipts_recorded = not emitted_tracks
        return tuple(emitted)

    def report(self, *, duration_ticks: int | None = None) -> dict:
        """Return a JSON-serializable summary of command rates, delays and execution."""
        hz = self._hz
        if duration_ticks is not None:
            integer(duration_ticks, 0)
            span_ticks = duration_ticks
        elif self._first_tick is not None and self._last_tick is not None:
            span_ticks = max(0, self._last_tick - self._first_tick)
        else:
            span_ticks = 0
        duration_s = span_ticks / hz if hz else 0.0
        scale = (60.0 / duration_s) if duration_s > 0 else 0.0
        mean_delay_s = (
            (self._delay_ticks_sum / self._delay_samples) / hz
            if self._delay_samples and hz
            else 0.0
        )
        max_delay_s = (self._delay_ticks_max / hz) if self._delay_samples and hz else 0.0
        return {
            "seat": self._seat,
            "hz": hz,
            "enabled": bool(self._config.enabled),
            "first_tick": self._first_tick,
            "last_tick": self._last_tick,
            "duration_ticks": span_ticks,
            "duration_s": round(duration_s, 6),
            "calls": self._calls,
            "decisions": self._decisions,
            "skipped_decisions": self._skipped_decisions,
            "submitted_orders": self._submitted,
            "dispatched_orders": self._dispatched,
            "effective_orders": self._effective,
            "duplicate_orders": self._duplicates,
            "conflict_orders": self._conflicts,
            "dropped_invalid": self._dropped_invalid,
            "expired_orders": self._expired,
            "cancelled_orders": self._cancelled,
            "rate_limited_orders": self._rate_limited,
            "dropped_by_reason": dict(sorted(self._dropped_by_reason.items())),
            "pending_orders": len(self._queue),
            "accepted_orders": self._accepted,
            "accepted_duplicate_orders": self._accepted_duplicates,
            "rejected_orders": self._rejected,
            "rejected_by_reason": dict(sorted(self._rejected_by_reason.items())),
            "started_orders": self._started,
            "accepted_not_started_orders": max(0, self._accepted - self._started),
            "pending_verdict_orders": sum(1 for t in self._in_flight if t.verdict == "pending"),
            "unresolved_orders": self._unresolved,
            "effective_opm": round(self._effective * scale, 4),
            "started_opm": round(self._started * scale, 4),
            "peak_orders_per_minute": self._peak_minute,
            "peak_burst_orders": (
                self._peak_burst if self._config.burst_window_s is not None else None
            ),
            "burst_window_s": self._config.burst_window_s,
            "mean_reaction_delay_s": round(mean_delay_s, 6),
            "max_reaction_delay_s": round(max_delay_s, 6),
            "units": dict(UNITS),
        }


def wrap_controllers(controllers: Mapping[int, object],
                     config: CadenceConfig | Mapping[int, CadenceConfig] | None = None
                     ) -> dict[int, CadencePolicy]:
    """Wrap each seat controller in its own independent ``CadencePolicy`` instance."""
    if not isinstance(controllers, Mapping):
        raise TypeError("controllers must map seat IDs to callables")
    if config is None or isinstance(config, CadenceConfig):
        per_seat = {seat: config or UNLIMITED for seat in controllers}
    elif isinstance(config, Mapping):
        unknown = set(config) - set(controllers)
        if unknown:
            raise ValueError(f"cadence config for unknown seats: {sorted(unknown)}")
        per_seat = {seat: config.get(seat, UNLIMITED) for seat in controllers}
    else:
        raise TypeError("config must be a CadenceConfig, a seat mapping, or None")
    return {seat: CadencePolicy(fn, per_seat[seat]) for seat, fn in controllers.items()}


def measure_trace(events, *, hz: int, duration_ticks: int | None = None,
                  burst_window_s: float | None = None, seats=None, rules=None) -> dict:
    """Measure real per-seat command counts, rates, receipts and actual starts from World.events.

    Duplicate re-issues of an actor's already-active persistent order are reported under
    ``accepted_duplicate_orders`` and excluded from ``accepted_effective_orders`` and OPM.
    """
    integer(hz, 1)
    if burst_window_s is not None and number(burst_window_s, 0) <= 0:
        raise ValueError("burst_window_s must be positive")
    if duration_ticks is not None:
        integer(duration_ticks, 0)

    seat_ids: set[int] = set()
    if seats is not None:
        for seat in seats:
            seat_ids.add(integer(seat, 1))

    max_tick = 0
    for ev in events:
        t = ev.get("tick", 0)
        if t > max_tick:
            max_tick = t
        owner = ev.get("owner")
        if type(owner) is int and owner >= 1:
            seat_ids.add(owner)

    span_ticks = max_tick if duration_ticks is None else duration_ticks
    duration_s = span_ticks / hz
    minute_ticks = 60 * hz
    burst_ticks = _ticks(burst_window_s, hz) if burst_window_s is not None else None

    def _new_seat(seat: int) -> dict:
        return {
            "seat": seat,
            "submitted": 0,
            "accepted": 0,
            "accepted_effective": 0,
            "accepted_duplicate": 0,
            "rejected": 0,
            "rejected_by_reason": Counter(),
            "started": 0,
            "submitted_ticks": [],
            "effective_ticks": [],
            "effective_by_verb": Counter(),
        }

    stats = {seat: _new_seat(seat) for seat in sorted(seat_ids)}

    # Active persistent order key per actor: (verb, target, point, item).
    active_order: dict[int, tuple] = {}
    # Accepted effective non-instant orders awaiting an execution event:
    # actor -> (owner, verb, target)
    pending_start: dict[int, tuple[int, str, int]] = {}

    # Same-tick buffers for events emitted inside World._install before "accepted".
    current_tick = None
    queued_at_tick: Counter[tuple[int, str]] = Counter()
    cancelled_at_tick: Counter[int] = Counter()
    foundation_at_tick: dict[int, list[int]] = {}
    reseeding_at_tick: dict[int, list[int]] = {}
    unloaded_at_tick: Counter[int] = Counter()
    market_buy_at_tick: Counter[tuple[int, str]] = Counter()
    market_sell_at_tick: Counter[tuple[int, str]] = Counter()
    tribute_at_tick: Counter[tuple[int, int, str]] = Counter()
    build_cancelled_at_tick: Counter[int] = Counter()
    rally_at_tick: Counter[int] = Counter()

    # Accepted deferred system orders awaiting commit events at tick T or T + 1.
    pending_resign: dict[int, int] = {}                    # owner -> max_commit_tick
    pending_diplomacy: dict[tuple[int, int], tuple[str, int]] = {}  # (owner, target) -> (verb, max_commit_tick)
    pending_gate: dict[int, tuple[int, str, int, int]] = {}         # actor -> (owner, verb, target, max_commit_tick)

    def _mark_started(actor: int) -> None:
        info = pending_start.pop(actor, None)
        if info is not None:
            stats[info[0]]["started"] += 1

    for ev in events:
        tick = ev.get("tick", 0)
        if tick != current_tick:
            current_tick = tick
            queued_at_tick.clear()
            cancelled_at_tick.clear()
            foundation_at_tick.clear()
            reseeding_at_tick.clear()
            unloaded_at_tick.clear()
            market_buy_at_tick.clear()
            market_sell_at_tick.clear()
            tribute_at_tick.clear()
            build_cancelled_at_tick.clear()
            rally_at_tick.clear()
            pending_resign = {k: due for k, due in pending_resign.items() if due >= tick}
            pending_diplomacy = {
                k: v for k, v in pending_diplomacy.items() if v[1] >= tick
            }
            pending_gate = {k: v for k, v in pending_gate.items() if v[3] >= tick}

        kind = ev.get("event")
        actor = ev.get("actor", 0)

        if kind == "spawn":
            if rules is not None:
                spec = rules.types.get(ev.get("kind_name", ""))
                if spec is not None:
                    init_verb = "guard" if spec.footprint else "idle"
                    active_order[actor] = (init_verb, 0, None, "")
            elif ev.get("foundation"):
                active_order[actor] = ("guard", 0, None, "")
        elif kind == "queued":
            queued_at_tick[(actor, ev.get("item", ""))] += 1
        elif kind == "cancelled":
            cancelled_at_tick[actor] += 1
        elif kind == "foundation":
            builder = ev.get("builder", 0)
            foundation_at_tick.setdefault(builder, []).append(actor)
        elif kind == "reseeding":
            builder = ev.get("builder", 0)
            reseeding_at_tick.setdefault(builder, []).append(actor)
        elif kind == "unloaded":
            carrier = ev.get("carrier", 0)
            unloaded_at_tick[carrier] += 1
        elif kind == "market_buy":
            market_buy_at_tick[(actor, ev.get("item", ""))] += 1
        elif kind == "market_sell":
            market_sell_at_tick[(actor, ev.get("item", ""))] += 1
        elif kind == "tribute":
            tribute_at_tick[(actor, ev.get("recipient", 0), ev.get("item", ""))] += 1
        elif kind == "build_cancelled":
            build_cancelled_at_tick[actor] += 1
            if not ev.get("renewing"):
                active_order.pop(actor, None)
                pending_start.pop(actor, None)
            for other, prev in list(active_order.items()):
                if prev[1] == actor and prev[0] in ("finish", "repair"):
                    active_order[other] = ("idle", 0, None, "")
                    pending_start.pop(other, None)
        elif kind == "rally":
            rally_at_tick[actor] += 1
        elif kind == "rallied":
            pt = ev.get("point")
            active_order[actor] = (ev.get("verb", "move"), 0, tuple(pt) if pt is not None else None, "")
        elif kind == "rejected":
            owner = ev["owner"]
            row = stats.setdefault(owner, _new_seat(owner))
            row["submitted"] += 1
            row["rejected"] += 1
            row["rejected_by_reason"][ev.get("reason") or "rejected"] += 1
            row["submitted_ticks"].append(tick)
        elif kind == "accepted":
            owner = ev["owner"]
            row = stats.setdefault(owner, _new_seat(owner))
            row["submitted"] += 1
            row["accepted"] += 1
            row["submitted_ticks"].append(tick)
            verb = ev.get("verb", "")
            target = ev.get("target", 0)
            point = ev.get("point")
            point_key = tuple(point) if point is not None else None
            item = ev.get("item", "")
            key = (verb, target, point_key, item)

            if verb in PERSISTENT_VERBS and active_order.get(actor) == key:
                row["accepted_duplicate"] += 1
                continue

            row["accepted_effective"] += 1
            row["effective_ticks"].append(tick)
            row["effective_by_verb"][verb] += 1

            if verb in ("train", "research"):
                if queued_at_tick[(actor, item)] > 0:
                    queued_at_tick[(actor, item)] -= 1
                    row["started"] += 1
            elif verb in ("cancel", "cancel_job"):
                if cancelled_at_tick[actor] > 0:
                    cancelled_at_tick[actor] -= 1
                    row["started"] += 1
            elif verb == "build":
                sites = foundation_at_tick.get(actor)
                if sites:
                    uid = sites.pop(0)
                    row["started"] += 1
                    active_order[actor] = ("finish", uid, None, "")
                    pending_start.pop(actor, None)
            elif verb == "renew":
                sites = reseeding_at_tick.get(actor)
                if sites:
                    fid = sites.pop(0)
                    row["started"] += 1
                    active_order[actor] = ("finish", fid, None, "")
                    pending_start.pop(actor, None)
            elif verb == "unload":
                if unloaded_at_tick[actor] > 0:
                    unloaded_at_tick[actor] = 0
                    row["started"] += 1
            elif verb == "buy":
                if market_buy_at_tick[(actor, item)] > 0:
                    market_buy_at_tick[(actor, item)] -= 1
                    row["started"] += 1
            elif verb == "sell":
                if market_sell_at_tick[(actor, item)] > 0:
                    market_sell_at_tick[(actor, item)] -= 1
                    row["started"] += 1
            elif verb == "tribute":
                if tribute_at_tick[(actor, target, item)] > 0:
                    tribute_at_tick[(actor, target, item)] -= 1
                    row["started"] += 1
            elif verb == "cancel_build":
                if build_cancelled_at_tick[actor] > 0:
                    build_cancelled_at_tick[actor] -= 1
                    row["started"] += 1
            elif verb == "stance":
                row["started"] += 1
            elif verb == "rally":
                if rally_at_tick[actor] > 0:
                    rally_at_tick[actor] -= 1
                    row["started"] += 1
            elif verb == RESIGN:
                pending_resign[owner] = tick + 1
            elif verb in DIPLOMACY:
                pending_diplomacy[(owner, target)] = (verb, tick + 1)
            elif verb in GATES:
                pending_gate[actor] = (owner, verb, target, tick + 1)
            elif verb in ("idle", "guard"):
                active_order[actor] = key
                pending_start.pop(actor, None)
                row["started"] += 1
            elif verb in PERSISTENT_VERBS:
                active_order[actor] = key
                pending_start[actor] = (owner, verb, target)
        elif kind == "resigned":
            owner = ev.get("owner")
            if owner in pending_resign:
                pending_resign.pop(owner, None)
                stats[owner]["started"] += 1
        elif kind == "offered":
            owner, peer, pact = ev.get("owner"), ev.get("peer"), ev.get("pact", "")
            entry = pending_diplomacy.get((owner, peer))
            if entry is not None and entry[0] == f"offer_{pact}":
                pending_diplomacy.pop((owner, peer), None)
                stats[owner]["started"] += 1
        elif kind == "pact_began":
            a, b, pact = ev.get("owner"), ev.get("peer"), ev.get("pact", "")
            for first, second in ((a, b), (b, a)):
                entry = pending_diplomacy.get((first, second))
                if entry is not None and entry[0] == f"accept_{pact}":
                    pending_diplomacy.pop((first, second), None)
                    stats[first]["started"] += 1
        elif kind == "pact_ended":
            if ev.get("reason") == "break":
                a, b, pact = ev.get("owner"), ev.get("peer"), ev.get("pact", "")
                for first, second in ((a, b), (b, a)):
                    entry = pending_diplomacy.get((first, second))
                    if entry is not None and entry[0] == f"break_{pact}":
                        pending_diplomacy.pop((first, second), None)
                        stats[first]["started"] += 1
        elif kind == "offer_ended":
            why = ev.get("reason")
            a, b = ev.get("owner"), ev.get("peer")
            if why == "withdraw":
                entry = pending_diplomacy.get((a, b))
                if entry is not None and entry[0] == "withdraw_offer":
                    pending_diplomacy.pop((a, b), None)
                    stats[a]["started"] += 1
            elif why == "decline":
                entry = pending_diplomacy.get((b, a))
                if entry is not None and entry[0] == "decline_offer":
                    pending_diplomacy.pop((b, a), None)
                    stats[b]["started"] += 1
        elif kind == "gate_control":
            entry = pending_gate.get(actor)
            if entry is not None and entry[:3] == (ev.get("owner"), ev.get("verb"), ev.get("peer")):
                pending_gate.pop(actor, None)
                stats[entry[0]]["started"] += 1
        elif kind == "start":
            _mark_started(actor)
        elif kind == "fire":
            info = pending_start.get(actor)
            if info is not None and info[1] in ("attack", "assault", "patrol"):
                _mark_started(actor)
        elif kind == "arrive":
            info = pending_start.get(actor)
            if info is not None and info[1] in ("move", "assault", "attack"):
                _mark_started(actor)
            prev = active_order.get(actor)
            if prev is not None and prev[0] in ("move", "assault", "attack"):
                active_order[actor] = ("guard" if prev[0] == "assault" else "idle", 0, None, "")
        elif kind == "delivery":
            info = pending_start.get(actor)
            if info is not None and info[1] == "gather":
                _mark_started(actor)
        elif kind == "depleted":
            info = pending_start.get(actor)
            if info is not None and info[1] == "gather":
                _mark_started(actor)
            active_order[actor] = ("idle", 0, None, "")
        elif kind == "boarded":
            info = pending_start.get(actor)
            if info is not None and info[1] == "board":
                _mark_started(actor)
            active_order[actor] = ("idle", 0, None, "")
        elif kind == "full":
            pending_start.pop(actor, None)
            active_order[actor] = ("idle", 0, None, "")
        elif kind == "blocked":
            prev = active_order.get(actor)
            if prev is not None and prev[0] == "board":
                pending_start.pop(actor, None)
                active_order[actor] = ("idle", 0, None, "")
        elif kind in ("constructed", "renewed"):
            for builder, info in list(pending_start.items()):
                if info[1] == "finish" and info[2] == actor:
                    _mark_started(builder)
            for builder, prev in list(active_order.items()):
                if prev[0] == "finish" and prev[1] == actor:
                    active_order.pop(builder, None)
        elif kind == "repaired":
            worker = ev.get("worker", 0)
            info = pending_start.get(worker)
            if info is not None and info[1] == "repair" and info[2] == actor:
                _mark_started(worker)
            if worker:
                active_order[worker] = ("idle", 0, None, "")
            for other, prev in list(active_order.items()):
                if prev[0] == "repair" and prev[1] == actor:
                    active_order[other] = ("idle", 0, None, "")
                    pending_start.pop(other, None)
        elif kind == "repair_halted":
            pending_start.pop(actor, None)
            active_order[actor] = ("idle", 0, None, "")
        elif kind in ("trade_loaded", "trade_delivered"):
            info = pending_start.get(actor)
            if info is not None and info[1] == "trade":
                _mark_started(actor)
        elif kind == "trade_ended":
            pending_start.pop(actor, None)
            active_order[actor] = ("idle", 0, None, "")
        elif kind == "heal":
            info = pending_start.get(actor)
            if info is not None and info[1] == HEAL:
                _mark_started(actor)
        elif kind == "relic_taken":
            info = pending_start.get(actor)
            if info is not None and info[1] == "take_relic":
                _mark_started(actor)
            active_order[actor] = ("idle", 0, None, "")
        elif kind == "relic_stored":
            info = pending_start.get(actor)
            if info is not None and info[1] == "store_relic":
                _mark_started(actor)
            active_order[actor] = ("idle", 0, None, "")
        elif kind == "relic_dropped":
            if ev.get("reason") == "ordered":
                info = pending_start.get(actor)
                if info is not None and info[1] == "drop_relic":
                    _mark_started(actor)
                active_order[actor] = ("idle", 0, None, "")
        elif kind == "relic_depository_full":
            pending_start.pop(actor, None)
            active_order[actor] = ("idle", 0, None, "")
        elif kind in ("death", "removed"):
            active_order.pop(actor, None)
            pending_start.pop(actor, None)
            pending_gate.pop(actor, None)
            for other, prev in list(active_order.items()):
                if prev[1] == actor and prev[0] in ("finish", "board", "repair", "store_relic", HEAL):
                    active_order.pop(other, None)
                    pending_start.pop(other, None)

    scale = (60.0 / duration_s) if duration_s > 0 else 0.0
    output_seats = {}
    for seat in sorted(stats):
        row = stats[seat]
        eff_ticks = row["effective_ticks"]
        sub_ticks = row["submitted_ticks"]
        distinct_ticks = sorted(set(eff_ticks))
        min_gap_s = (
            min(b - a for a, b in zip(distinct_ticks, distinct_ticks[1:])) / hz
            if len(distinct_ticks) >= 2
            else None
        )
        output_seats[seat] = {
            "seat": seat,
            "submitted_orders": row["submitted"],
            "accepted_orders": row["accepted"],
            "accepted_effective_orders": row["accepted_effective"],
            "accepted_duplicate_orders": row["accepted_duplicate"],
            "rejected_orders": row["rejected"],
            "rejected_by_reason": dict(sorted(row["rejected_by_reason"].items())),
            "started_orders": row["started"],
            "accepted_not_started_orders": max(0, row["accepted_effective"] - row["started"]),
            "submitted_opm": round(row["submitted"] * scale, 4),
            "effective_opm": round(row["accepted_effective"] * scale, 4),
            "started_opm": round(row["started"] * scale, 4),
            "peak_submitted_per_minute": _peak_in_window(sub_ticks, minute_ticks),
            "peak_effective_per_minute": _peak_in_window(eff_ticks, minute_ticks),
            "peak_submitted_burst": (
                _peak_in_window(sub_ticks, burst_ticks) if burst_ticks is not None else None
            ),
            "peak_effective_burst": (
                _peak_in_window(eff_ticks, burst_ticks) if burst_ticks is not None else None
            ),
            "command_ticks": len(distinct_ticks),
            "min_command_tick_gap_s": round(min_gap_s, 6) if min_gap_s is not None else None,
            "effective_by_verb": dict(sorted(row["effective_by_verb"].items())),
        }

    return {
        "hz": hz,
        "duration_ticks": span_ticks,
        "duration_s": round(duration_s, 6),
        "burst_window_s": burst_window_s,
        "units": dict(UNITS),
        "seats": output_seats,
    }


__all__ = [
    "ALL_VERBS",
    "ATOMIC_SYSTEM_VERBS",
    "BASE_ONE_SHOT_VERBS",
    "BASE_PERSISTENT_VERBS",
    "BASE_VERBS",
    "CadenceConfig",
    "CadencePolicy",
    "DEFERRED_SYSTEM_VERBS",
    "ONE_SHOT_VERBS",
    "PERSISTENT_VERBS",
    "PendingOrder",
    "QUEUEABLE_VERBS",
    "SYSTEM_MODULE_VERBS",
    "SYSTEM_ONE_SHOT_VERBS",
    "SYSTEM_PERSISTENT_VERBS",
    "SYSTEM_VERBS",
    "UNLIMITED",
    "UNITS",
    "measure_trace",
    "wrap_controllers",
]
