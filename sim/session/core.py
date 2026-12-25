"""Synchronous seat control. Only the host sees the referee and other seats."""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path

from ..economy import audit
from ..model import Order, View
from ..rules import integer
from ..run import report
from . import codec
from .codec import Limits, digest, require
from .factory import construct, specification
from .orders import Receipt, copy_policy, prepare, seat_list


@dataclass(frozen=True, slots=True)
class Step:
    index: int
    tick: int
    time: float
    status: str
    winners: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Frame:
    """The commands leading to this observation. At index 0 both tuples are empty."""
    step: Step
    view: View
    orders: tuple[Order, ...]
    receipts: tuple[Receipt, ...]
    active: bool


def observed(view):
    """What a recorded observation digest covers: every field but ``commands``.

    Each frame of a recording already holds and verifies the receipts that field follows from,
    and recordings from before the field keep their digests.
    """
    row = asdict(view)
    del row["commands"]
    return row


def _checkpoint(world, views, events):
    return dict(
        tick=world.tick, state=digest((world.checksum(), report(world))),
        events=digest(events),
        observations={str(k): digest(observed(view)) for k, view in views.items()},
    )


class Session:
    """A trusted game host. Use observe/receipts or replay for a single seat."""
    def __init__(self):
        raise TypeError("use Session.match, arena, scenario, create or load")

    @classmethod
    def create(cls, mode, config, *, manual=None, policies=None, seed=None, reverse=False,
               interval=None, rules=None, book=None, factories=None, limits=Limits()):
        spec = specification(mode, config, seed, reverse, interval, rules, book, limits)
        self = cls._start(spec, factories, limits)
        if manual is None:
            if policies is not None and not isinstance(policies, Mapping):
                raise TypeError("policies must map seat IDs to callables")
            manual = set(self.seats) - self._native.keys() - set(policies or {})
        return self.control(manual=manual, policies=policies)

    @classmethod
    def match(cls, config=None, **options):
        return cls.create("match", {} if config is None else config, **options)

    @classmethod
    def arena(cls, config, **options):
        return cls.create("arena", config, **options)

    @classmethod
    def scenario(cls, config, **options):
        return cls.create("scenario", config, **options)

    @classmethod
    def _start(cls, spec, factories, limits):
        self = cls.__new__(cls)
        self._spec, self._limits = spec, limits
        w, self._native, self._interval = construct(spec, factories, limits)
        self._world = w
        self._views = {k: w.observe(k) for k in sorted(w.players)}
        self._initial = _checkpoint(w, self._views, w.events)
        self._log = []
        self._count = 0
        self._last, self._batches = {}, {}
        self._manual, self._policies = (), {}
        return self

    @property
    def seats(self):
        return tuple(self._views)

    @property
    def active(self):
        return tuple(k for k in self.seats if not self.done and not self._world.players[k].defeated)

    @property
    def manual(self):
        return self._manual

    @property
    def external(self):
        """All manual seats and callbacks. They have the same on-disk representation."""
        return tuple(sorted((*self.manual, *self._policies)))

    @property
    def required(self):
        active = set(self.active)
        return tuple(k for k in self.manual if k in active)

    @property
    def tick(self):
        return self._world.tick

    @property
    def hz(self):
        return self._world.hz

    @property
    def time(self):
        return self._world.time

    @property
    def interval_ticks(self):
        return self._interval

    @property
    def done(self):
        return self._world.outcome is not None

    @property
    def turn(self):
        world = self._world
        status = world.outcome or {"status": "running", "winners": ()}
        return Step(len(self._log), world.tick, world.time, status["status"], tuple(status["winners"]))

    @property
    def terrain(self):
        return self._world.grid.rows

    def observe(self, seat):
        if integer(seat, 1) not in self._views:
            raise ValueError("unknown seat")
        return self._views[seat]

    def receipts(self, seat):
        self.observe(seat)
        return self._last.get(seat, ())

    def frame(self, seat):
        return Frame(self.turn, self.observe(seat), self._batches.get(seat, ()),
                     self.receipts(seat), seat in self.active)

    def referee_report(self):
        """Contains information outside seat views. Do not give this to policies."""
        return deepcopy(report(self._world))

    def referee_events(self):
        return tuple(deepcopy(self._world.events))

    def control(self, *, manual=(), policies=None):
        """Replace all assignments. Remaining seats use native policies or hold orders."""
        policies = {} if policies is None else policies
        if not isinstance(policies, Mapping):
            raise TypeError("policies must map seat IDs to callables")
        manual = seat_list(manual, self.seats)
        callbacks = seat_list(policies, set(self.seats) - set(manual))
        copied = {k: copy_policy(policies[k]) for k in callbacks}
        self._manual, self._policies = manual, copied
        return self

    def fork(self, *, manual=None, policies=None):
        other = deepcopy(self)
        if manual is not None or policies is not None:
            other.control(manual=() if manual is None else manual, policies=policies)
        return other

    def step(self, orders=None, *, ticks=None):
        """Commit a simultaneous batch. Empty sequences explicitly keep current commands."""
        if self.done:
            raise ValueError("session finished")
        orders = {} if orders is None else orders
        if not isinstance(orders, Mapping) or seat_list(orders, self.required) != self.required:
            raise ValueError(f"expected one batch per active manual seat {self.required}")
        world, limits = self._world, self._limits
        ticks = self._interval if ticks is None else integer(ticks, 1)
        end = min(world.tick + ticks, world.limit)
        require(end <= limits.ticks and len(self._log) < limits.frames, "step budget exceeded")
        available = limits.orders - self._count
        batches = {}

        def accept(k, raw):
            nonlocal available
            batches[k] = prepare(self._views[k], raw, available)
            available -= len(batches[k])

        for k in self.required:
            accept(k, orders[k])
        # Never advance callback or controller memory if a later batch is malformed.
        native = deepcopy(self._native)
        plugins = {k: copy_policy(fn) for k, fn in self._policies.items()}
        active = self.active
        for k in active:
            if k not in batches:
                callback = plugins.get(k, native.get(k))
                accept(k, () if callback is None else callback(self._views[k]))

        # World.events is an append-only log. Copy the physical state, not the entire
        # history every turn. Publish all state only after successful validation.
        memo = {id(world.events): []}
        # Session rules are round-tripped through Rules.from_dict. The two
        # profile tables map names to frozen values. Applying research replaces
        # entries or the tables themselves. No mutable table crosses a commit.
        for player in world.players.values():
            for table in (player.types, player.definitions):
                memo[id(table)] = table.copy()
        fresh = deepcopy(world, memo)
        batches = {k: batches[k] for k in active}
        raw = fresh.advance(batches, until=end / world.hz)
        audit(fresh)
        require(len(fresh.units) + len(fresh.nodes) + len(fresh.players) <= limits.entities,
                "entity budget exceeded")
        receipts = {k: [] for k in active}
        submitted = ((k, order) for k, batch in batches.items() for order in batch)
        for (seat, actor, reason), (k, order) in zip(raw, submitted, strict=True):
            require((seat, actor) == (k, order.actor), "inconsistent engine receipt")
            # Never expose private target translations, hidden blocker type or location.
            public = "rejected" if reason in ("occupied", "no_landing") else reason
            receipts[k].append(Receipt(actor, order.verb, not reason, public))
        views = {k: fresh.observe(k) for k in self.seats}
        entry = dict(ticks=ticks, external=list(self.external),
                     orders={str(k): [asdict(o) for o in batch] for k, batch in batches.items()},
                     receipts=raw, checkpoint=_checkpoint(fresh, views, fresh.events))
        world.events.extend(fresh.events)
        fresh.events = world.events
        self._world, self._views, self._batches = fresh, views, batches
        self._native, self._policies = native, plugins
        self._last = {k: tuple(items) for k, items in receipts.items()}
        self._count = limits.orders - available
        self._log.append(entry)
        return self.turn

    def _payload(self):
        return dict(schema="sim.session.v1", start=self._spec, initial=self._initial,
                    frames=self._log, external=list(self.external))

    @property
    def checksum(self):
        """Content digest for the entire current recording, including the opening."""
        return digest(self._payload())

    def dumps(self):
        return codec.document(self._payload(), self._limits)

    def save(self, path):
        blob = self.dumps()
        with Path(path).open("xb") as f:
            f.write(blob)
        return self.checksum

    @classmethod
    def load(cls, path, *, limits=Limits(), expected=None, at=None, factories=None, policies=None):
        from .replay import reconstruct
        return reconstruct(cls, codec.read(path, limits), limits, expected=expected, at=at,
                           factories=factories, policies=policies)

    @classmethod
    def loads(cls, data, *, limits=Limits(), expected=None, at=None, factories=None, policies=None):
        from .replay import reconstruct
        return reconstruct(cls, codec.decode(data, limits), limits, expected=expected, at=at,
                           factories=factories, policies=policies)

    @classmethod
    def verify(cls, path, *, expected=None, limits=Limits(), factories=None):
        return cls.load(path, expected=expected, limits=limits, factories=factories).turn

    @classmethod
    def replay(cls, path, seat, *, expected=None, limits=Limits(), factories=None):
        """Do not expose even a prefix until all frames, including the suffix, verify."""
        from .replay import reconstruct
        frames = []
        reconstruct(cls, codec.read(path, limits), limits, expected=expected,
                    factories=factories, capture=(seat, frames))
        return tuple(frames)
