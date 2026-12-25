"""State and command protocol. State is private to each world. Views are immutable."""
from __future__ import annotations

from dataclasses import dataclass, field, fields, make_dataclass, replace
from .rules import Cost, FREE, Spec, Tech, integer, cost

Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Slot:
    """Distinct positive player IDs. None is a solo team, even among other solo slots."""
    id: int
    team: int | None = None
    stock: Cost = FREE
    age: int = 1
    cap: int = 200
    techs: tuple[str, ...] = ()
    facing: int = 0  # optional local positive x for spatial tie breaks
    civ: str = ""

    def __post_init__(self):
        integer(self.id, 1)
        if not isinstance(self.civ, str):
            raise ValueError("civilization must be a string")
        if type(self.facing) is not int or self.facing not in (-1,0,1):
            raise ValueError("facing must be -1, 0 or 1")
        if self.team is not None:
            integer(self.team)
        integer(self.age, 1)
        integer(self.cap, 1)
        object.__setattr__(self, "stock", cost(self.stock))
        object.__setattr__(self, "techs", tuple(self.techs))

    @property
    def side(self):
        return self.team if self.team is not None else -self.id


@dataclass(frozen=True, slots=True)
class Order:
    """Orders are addressed to one actor. A list is a simultaneous intent per player."""
    actor: int
    verb: str
    target: int = 0
    point: Point | None = None
    item: str = ""


@dataclass(frozen=True, slots=True)
class Tribute(Order):
    """Instant, explicit net request. Orders without amount retain fixed-lot semantics."""
    amount: int = 0

    def __post_init__(self):
        if self.verb != "tribute" or self.point is not None:
            raise ValueError("a tribute amount is only valid for a targeted tribute")
        integer(self.amount, 1)


@dataclass(slots=True)
class Job:
    item: str
    ticks: int
    spent: Cost
    pop: int = 0


@dataclass(slots=True)
class Unit:
    id: int
    owner: int
    kind: str
    x: float
    y: float
    hp: float
    order: Order
    ready: int = 0
    windup: int = 0
    aiming: int = 0
    focus: int = 0
    last_target: Point | None = None
    path: list[Point] = field(default_factory=list)
    path_goal: tuple = ()
    blocked: int = 0
    started: bool = False
    queue: list[Job] = field(default_factory=list)
    builders_needed: int = 0
    renewing: bool = False
    resource_id: int = 0
    capacity_used: int = 0
    inside: int = 0
    cargo_kind: str = ""
    cargo: int = 0
    work: int = 0
    returning: bool = False
    mine: int = 0
    shot_no: int = 0

    @property
    def pos(self):
        return self.x, self.y

    def assign(self, order):
        self.order = order
        self.path.clear()
        self.path_goal = ()
        self.blocked = self.aiming = self.windup = self.focus = 0
        self.last_target = None
        self.started = False
        self.returning = False


@dataclass(slots=True)
class Node:
    id: int
    kind: str
    pos: Point
    amount: int
    medium: str
    farm: int = 0


@dataclass(frozen=True, slots=True)
class Shot:
    due: int
    source: int
    owner: int
    kind: str
    target: int
    damage: float
    aim: Point
    radius: float


@dataclass(frozen=True, slots=True)
class Contact:
    """Last known public facts, never a reference into mutable state."""
    id: int
    owner: int
    kind: str
    pos: Point
    hp: float
    tick: int
    finished: bool


@dataclass(frozen=True, slots=True)
class Own:
    id: int
    kind: str
    pos: Point
    hp: float
    order: Order
    ready: int
    inside: int
    capacity_used: int
    finished: bool
    queue: tuple[str, ...]
    cargo: int
    cargo_kind: str
    resource_id: int = 0


@dataclass(frozen=True, slots=True)
class ProjectileOwn(Own):
    """Own weapon benefits from leading. Never attached to foreign contacts."""
    projectile_lead: bool = False


@dataclass(frozen=True, slots=True)
class StanceOwn(Own):
    stance: int = 0


@dataclass(frozen=True, slots=True)
class StanceProjectileOwn(ProjectileOwn):
    stance: int = 0


class Row(tuple):
    """One receipt of ``World.issue``: ``(seat, actor, reason)``, and ``serial`` beside it.

    ``serial`` is ``(n, tick)`` if the World carried this order out as the n-th accepted command
    for the task of that unit, else None. While ``View.commands`` shows the same pair for the unit,
    no later command was accepted, whoever sent it. The World alone writes it, in the order of
    execution. It is no element: equality, ``repr``, JSON and digests are those of the plain tuple.
    Copies and pickles keep it. ``tuple(row)`` drops it.
    """
    serial = None

    @classmethod
    def of(cls, seat, actor, reason, serial=None):
        row = cls((seat, actor, reason))
        if serial is not None:
            row.serial = serial
        return row


class _Commands:
    """``view.commands``: (own unit, accepted commands for its task so far, tick of the last one).

    An accepted repeat of the same order changes nothing else that a seat can see. The rows follow
    from the receipts and are no dataclass field: equality, ``repr``, ``asdict`` and every digest
    of an observation stay what they were before the rows existed. Copies and pickles keep them.
    ``dataclasses.replace`` knows fields only, so use ``amended`` to change a view.
    """
    __slots__ = ("commands",)

    def __post_init__(self):
        object.__setattr__(self, "commands", ())

    def __reduce__(self):
        return _view, (type(self), tuple(getattr(self, f.name) for f in fields(self)), self.commands)


def _view(cls, values, commands):
    return with_commands(cls(*values), commands)


def with_commands(view, rows):
    """Attach the rows to a view that nobody else holds yet."""
    object.__setattr__(view, "commands", rows)
    return view


def amended(view, **changes):
    return with_commands(replace(view, **changes), view.commands)


@dataclass(frozen=True, slots=True)
class View(_Commands):
    tick: int
    hz: int
    owner: int
    allies: tuple[int, ...]
    stock: Cost
    age: int
    pop: int
    limit: int
    techs: tuple[str, ...]
    own: tuple[Own, ...]
    visible: tuple[Contact, ...]
    memory: tuple[Contact, ...]
    resources: tuple[tuple[int, str, Point, int, str, int], ...]
    # Seat-local visible worker handles only. No command or work-site identity.
    building_workers: tuple[int, ...] = ()
    active_players: tuple[int, ...] = ()
    pop_cap: int = 0
    civ: str = ""
    disabled: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SystemsView(View):
    """A View with private module facts. Only worlds with ``systems`` return it, so
    observation digests of the original engine never change."""
    partners: tuple[int, ...] = ()          # full partners: tribute, trade, shared sight
    vision: tuple[int, ...] = ()            # seats whose sight this seat uses
    relations: object = None                # sim.relations.RelationView of this seat only
    quotes: tuple = ()                      # public market prices (sim.exchange.Quote)
    routes: tuple[tuple[int, int, str, int], ...] = ()   # own (trader, handle, phase, cargo)
    resign_pending: bool = False
    modules: tuple[str, ...] = ()           # attached system names (public match settings)
    objectives: object = None               # sim.objectives.ObjectiveView of this seat only
    # (own resource handle, source name) for nodes this seat has seen, newest handle last.
    harvest_sources: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True, slots=True)
class LivestockView(SystemsView):
    """Current resource handles, controlling seats, live flags and own destinations."""
    livestock: tuple[tuple[int, int, bool, Point | None], ...] = ()


# Keep the existing observation schemas unchanged when this module is off.
Activity = tuple[int, int, int, int, int]  # owner, local handle, last move, attempts, queue %
Launch = tuple[int, int, str, str]  # release tick, shooter seat, shooter type, own target type


@dataclass(frozen=True, slots=True)
class IncomingView(SystemsView):
    incoming: tuple[Launch, ...] = ()
    activity: tuple[Activity, ...] = ()


@dataclass(frozen=True, slots=True)
class LivestockIncomingView(LivestockView):
    incoming: tuple[Launch, ...] = ()
    activity: tuple[Activity, ...] = ()


# (tick, attacker seat or -1, visible attacker kind or "", own kind, own position, own id).
# No attacker position or object id. The last row can predate the alert horizon.
Threat = tuple[int, int, str, str, Point, int]


@dataclass(frozen=True, slots=True)
class ThreatView(IncomingView):
    threats: tuple[Threat, ...] = ()


@dataclass(frozen=True, slots=True)
class LivestockThreatView(LivestockIncomingView):
    threats: tuple[Threat, ...] = ()


# Release tick, addressed own unit, hostile type and last observed launch contact.
WarningCue = tuple[int, int, str, Point]


@dataclass(frozen=True, slots=True)
class ReactionView(ThreatView):
    warnings: tuple[WarningCue, ...] = ()


@dataclass(frozen=True, slots=True)
class LivestockReactionView(LivestockThreatView):
    warnings: tuple[WarningCue, ...] = ()


# Wild and herd animals in sight: own resource handle or 0 for an animal without a site, species,
# behavior, what it is seen doing, position, hit points, full hit points, controlling seat or 0.
AnimalRow = tuple[int, str, str, str, Point, float, float, int]


def _with_wildlife(base):
    cls = make_dataclass(base.__name__.replace("Livestock", "Wildlife"),
                         [("wildlife", tuple[AnimalRow, ...], ())],
                         bases=(base,), frozen=True, slots=True)
    cls.__module__ = __name__
    return cls


# Only worlds with the ``wildlife`` module return these.
WILDLIFE_VIEWS = {base: _with_wildlife(base) for base in (
    LivestockView, LivestockIncomingView, LivestockThreatView, LivestockReactionView)}
globals().update({cls.__name__: cls for cls in WILDLIFE_VIEWS.values()})


# Public scoreboard row: seat, civilization, current age, world tick it was entered.
RosterRow = tuple[int, str, int, int]


def _with_roster(base):
    cls = make_dataclass("Roster" + base.__name__, [("public_roster", tuple[RosterRow, ...], ())],
                         bases=(base,), frozen=True, slots=True)
    cls.__module__ = __name__  # importable by name, so views still pickle on Python 3.11
    return cls


# One subclass per observation schema. Used only by worlds with ``public_roster``.
ROSTER_VIEWS = {base: _with_roster(base) for base in (
    View, SystemsView, LivestockView, IncomingView, LivestockIncomingView, ThreatView,
    LivestockThreatView, ReactionView, LivestockReactionView, *WILDLIFE_VIEWS.values())}
globals().update({cls.__name__: cls for cls in ROSTER_VIEWS.values()})


@dataclass(slots=True)
class Player:
    slot: Slot
    stock: list[int]
    types: dict[str, Spec]
    age: int
    techs: list[str] = field(default_factory=list)
    visible: set[int] = field(default_factory=set)
    work_seen: dict[int, int] = field(default_factory=dict)
    # Referee IDs stay private. Handles are assigned in order of actual contact.
    handles: dict[int, int] = field(default_factory=dict)
    identities: dict[int, int] = field(default_factory=dict)
    memory: dict[int, Contact] = field(default_factory=dict)
    resources: dict[int, tuple] = field(default_factory=dict)
    totals: dict[str, list[int]] = field(default_factory=dict)
    next_id: int = 1
    pop: int = 0
    housing: int = 0
    reserved: int = 0
    defeated: bool = False
    definitions: dict[str, Tech] = field(default_factory=dict)
    rates: dict[str, float] = field(default_factory=dict)
    supplies: dict[str, tuple[str, int]] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    disabled: frozenset[str] = frozenset()
    extra_housing: int = 0

    @property
    def limit(self):
        return min(self.slot.cap, self.housing + self.extra_housing)

    def log_cost(self, reason, delta):
        acc = self.totals.setdefault(reason, [0, 0, 0, 0])
        for i, n in enumerate(delta):
            acc[i] += n
