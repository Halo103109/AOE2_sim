"""Atomic PER/XS seats over sim.session. An engineering harness, never a trainer.

Packages are supplied by the caller. No seat can select a native policy by
mistake. A match step is a half-open time interval [tick, tick + ticks).
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from typing import Any

from ..match import Match, openings
from ..model import amended
from ..rules import digest, integer
from ..session import Limits, Session
from ..session.orders import seat_list
from .host_catalog import Catalog
from .host_controller import for_match, labor
from .host_restart import machine_digest
from .host_scenario import load_for_match
from .language import ScriptError
from .worker_options import validate_worker_options


@dataclass(frozen=True, slots=True)
class Package:
    """A local source and its entry, before per-seat conditional expansion."""
    source: Any
    entry: str
    per_root: str = ""
    xs_root: str = ""
    defines: tuple[str, ...] = ()
    civ: str = ""


@dataclass(frozen=True, slots=True)
class Schedule:
    every: int = 2
    budget: int = 3_000_000
    allow_approximate: bool = False
    auto_gather: bool | str = False     # or host_controller.SHARES
    between_scans: bool = False
    batch_misses: bool = True

    def __post_init__(self):
        integer(self.every, 1)
        if integer(self.budget, 1) > 4_000_000:
            raise ValueError("invalid PER instruction budget")
        if any(type(x) is not bool for x in (self.allow_approximate, self.between_scans, self.batch_misses)):
            raise ValueError("expected boolean scheduling options")
        try:
            labor(self.auto_gather)
        except TypeError as exc:
            raise ValueError(str(exc)) from None
        if self.between_scans and (not self.auto_gather or self.every < 2):
            raise ValueError("worker pass requires auto_gather and a gap between scans")


def _hold(view):
    return ()


def _seat_error(exc, seat, tick=None):
    """Keep the existing local message; reports can use the trusted numeric fields instead."""
    where = f"seat {seat} before first scan" if tick is None else f"seat {seat}, tick {tick}"
    error = ScriptError(f"{where}: {exc}")
    error.seat, error.tick = seat, tick
    return error


class _Policy:
    """Session deep-copies this callable before each simultaneous step."""
    def __init__(self, controller, schedule):
        self.ai = controller
        self.schedule = schedule
        self.scans = self.steps = self.calls = self.manager_passes = 0
        self.accepted, self.rejected, self.blocked = Counter(), Counter(), Counter()
        self.maximum_steps = 0
        self.assisted = {}
        self.workers = Counter()
        self.first_blocked = None
        self.denied = Counter()
        self.approximations = {}

    def __call__(self, view):
        self.assisted = {}
        try:
            if view.tick % self.schedule.every:
                if not self.schedule.between_scans:
                    return ()
                orders = self.ai.allocate_idle(view)
                self.manager_passes += 1
                self.assisted = {o.actor: "manager/" for o in orders}
                return orders
            orders = self.ai(view)
        except ScriptError as exc:
            raise _seat_error(exc, view.owner, view.tick) from exc
        self.scans += 1
        self.steps += self.ai.steps
        self.maximum_steps = max(self.maximum_steps, self.ai.steps)
        self.calls += self.ai.xs_calls
        for key, count in self.ai.approximation_counts.items():
            if key not in self.approximations:
                self.approximations[key] = dict(calls=0, scans=0, first_tick=view.tick,
                                                first_rule=self.ai.first_approximation[key])
            row = self.approximations[key]
            row["calls"] += count
            row["scans"] += 1
        self.workers.update(u.order.verb for u in view.own
                            if u.finished and self.ai.rules.types[u.kind].gathers)
        self.blocked.update(reason for _, _, reason in self.ai.blocked)
        self.denied.update((op, name, reason) for op, name, reason in self.ai.blocked
                           if op in ("build", "train", "research"))
        if self.first_blocked is None and self.ai.blocked:
            self.first_blocked = [view.tick, *self.ai.blocked[0]]
        self.assisted = {actor: "helper/" for actor in self.ai.assisted}
        self.assisted.update({actor: "scout/" for actor in self.ai.scout_orders})
        self.assisted.update({actor: "retreat/" for actor in self.ai.retreat_orders})
        self.assisted.update({actor: "builder/" for actor in self.ai.builder_orders})
        self.assisted.update({actor: "approach/" for actor in self.ai.site_orders})
        self.assisted.update({actor: f"reaction/{kind}/" for actor, kind in self.ai.reaction_orders.items()})
        self.assisted.update({actor: f"groups/{kind}/" for actor, kind in self.ai.group_orders.items()})
        return orders

    def record(self, frame):
        if self.ai.awaiting is not None:
            self.ai.acknowledge(self.ai.awaiting, frame.receipts)
        for order, receipt in zip(frame.orders, frame.receipts, strict=True):
            name = self.assisted.get(order.actor, "") + order.verb
            if order.item:
                name += "/" + order.item
            if order.actor < 0:
                name = "livestock/" + name
            if receipt.accepted:
                self.accepted[name] += 1
            else:
                self.rejected[name+"/"+receipt.reason] += 1

    def report(self):
        state = self.ai.state
        # A deep copy or a new interpreter can reorder the source set.
        # The component digest preserves the report's insertion order.
        tags = Counter(x.split(":", 1)[0] for x in state.approximations)
        return dict(scans=self.scans, manager_passes=self.manager_passes, steps=self.steps,
                    maximum_steps=self.maximum_steps, xs_calls=self.calls,
                    xs_default_reads=state.xs.default_reads, accepted=dict(self.accepted),
                    rejected=dict(self.rejected), blocked=dict(self.blocked),
                    first_blocked=deepcopy(self.first_blocked), worker_observations=dict(self.workers),
                    denied_requests=[[*key, count] for key, count in self.denied.most_common(32)],
                    approximation_tags=dict(sorted(tags.items())),
                    trace_digest=state.trace.chain.hex(), machine_digest=machine_digest(self.ai))


class ScriptMatch:
    """A trusted referee. Only a frozen View is given to a script callback."""

    def __init__(self, config: Match, packages: Mapping[int, Package], *,
                 humans=(), idle=(), numbers=None, catalog=None, book=None,
                 seed=0, reverse=False, schedule=Schedule(), schedules=None, limits=Limits(), taunts=None,
                 board_after_arrival=(), building_repair=(), local_deposit=()):
        if not isinstance(config, Match) or not isinstance(packages, Mapping) or not packages:
            raise ValueError("expected a match with at least one script package")
        if type(reverse) is not bool or not isinstance(schedule, Schedule):
            raise ValueError("invalid match options")
        integer(seed)
        players = set(range(1, len(config.teams)+1))
        scripts = seat_list(packages, players)
        humans = seat_list(humans, players - set(scripts))
        idle = seat_list(idle, players - set(scripts) - set(humans))
        if set(scripts) | set(humans) | set(idle) != players:
            raise ValueError("every seat must be explicitly scripted, human, or idle")
        schedules = {} if schedules is None else schedules
        if not isinstance(schedules, Mapping):
            raise TypeError("schedules must map script seats to Schedule instances")
        seat_list(schedules, scripts)
        taunts = {} if taunts is None else taunts
        if not isinstance(taunts, Mapping):
            raise TypeError("taunts must map recipients to inbound events")
        seat_list(taunts, scripts)
        book = openings(book)
        if book.get("script_enemy_population"):
            raise ValueError("script_enemy_population requires the offline research driver")
        # Each override belongs to one scripted seat. Never modify the shared opening.
        enabled = {
            "script_board_after_arrival": seat_list(board_after_arrival, scripts),
            "script_building_repair": seat_list(building_repair, scripts),
            "script_local_deposit": seat_list(local_deposit, scripts),
        }
        for flag, seats in enabled.items():
            if seats and book.get(flag, True) is not True:
                raise ValueError(f"{flag} conflicts with the opening")
        catalog = catalog or Catalog()
        policies = {owner: _hold for owner in idle}
        identities = {}
        for owner in scripts:
            pkg, spec = packages[owner], schedules.get(owner, schedule)
            if not isinstance(pkg, Package) or not isinstance(spec, Schedule):
                raise TypeError("expected Package and Schedule")
            overrides = {flag: True for flag, seats in enabled.items() if owner in seats and flag not in book}
            seat_book = {**overrides, **book} if overrides else book
            validate_worker_options(seat_book, allow_approximate=spec.allow_approximate,
                                    auto_gather=spec.auto_gather)
            # Boarding retains its separate, pre-existing shared-opening policy.
            if ("script_board_after_arrival" in overrides
                    and (not spec.allow_approximate or spec.auto_gather is not True)):
                raise ValueError("seat options require approximate execution and full gathering")
            scenario = dict(humans=humans, numbers=numbers, civ=pkg.civ)
            try:
                program = load_for_match(pkg.source, pkg.entry, config, owner, per_root=pkg.per_root,
                                         xs_root=pkg.xs_root, defines=pkg.defines, **scenario)
                ai = for_match(program, config, owner, book=seat_book, catalog=catalog, seed=seed,
                               reverse=reverse, budget=spec.budget, allow_approximate=spec.allow_approximate,
                               auto_gather=spec.auto_gather, batch_misses=spec.batch_misses,
                               taunts=taunts.get(owner, ()), **scenario)
            except ScriptError as exc:
                raise _seat_error(exc, owner) from exc
            policies[owner] = _Policy(ai, spec)
            identities[str(owner)] = dict(script=program.digest, files=len(program.files),
                                          defines=sorted(program.defines), rules=len(program.rules),
                                          schedule=asdict(spec), player=ai.seat.ids[owner], civ=ai.seat.civ)
            identities[str(owner)].update(overrides)
            if ai.taunts:
                identities[str(owner)]["taunts"] = ai.taunts
        self._game = Session.match(config, seed=seed, reverse=reverse, interval=1,
                                   manual=humans, policies=policies, rules=catalog.rules, book=book,
                                   limits=limits)
        self._scripts = scripts
        self._limits = limits
        self._identity = dict(scenario=asdict(config), seed=seed, reverse=reverse, humans=humans, idle=idle,
                              numbering=sorted((numbers if numbers is not None else
                                                {p: p for p in players}).items()),
                              engine_rules=catalog.rules.fingerprint, catalog=catalog.digest,
                              opening=digest(book), scripts=identities, initial=self._game.checksum)
        self._input_digest = digest(self._identity)

    @property
    def turn(self):
        return self._game.turn

    @property
    def done(self):
        return self._game.done

    @property
    def required(self):
        """Active seats for which step() requires explicit external batches."""
        return self._game.required

    def observe(self, seat):
        return self._game.observe(seat)

    def frame(self, seat):
        return self._game.frame(seat)

    def fork(self):
        """Independent simulation, RNG streams, PER registers, XS arrays and history."""
        return deepcopy(self)

    def _policy(self, seat):
        return self._game._policies[seat]

    @property
    def interval(self):
        """Advance only as far as the next required script or worker pass."""
        gaps = []
        for seat in self._scripts:
            if seat not in self._game.active:
                continue
            cfg = self._policy(seat).schedule
            gaps.append(1 if cfg.between_scans else cfg.every-self.turn.tick % cfg.every)
        return min(gaps, default=1)

    def step(self, orders=None, *, ticks=None):
        gap = self.interval
        ticks = gap if ticks is None else integer(ticks, 1)
        if ticks > gap:
            raise ValueError("step would skip a scheduled scan")
        active = self._game.active
        turn = self._game.step(orders, ticks=ticks)
        for owner in self._scripts:
            if owner in active:
                self._policy(owner).record(self.frame(owner))
        return turn

    def run(self, until_tick):
        """Run an unattended interval up to a tick boundary or a natural terminal."""
        integer(until_tick, self.turn.tick)
        if until_tick > self._limits.ticks:
            raise ValueError("tick budget exceeded")
        if self.required and until_tick > self.turn.tick:
            raise ValueError("supply external orders with step()")
        while not self.done and self.turn.tick < until_tick:
            self.step(ticks=min(self.interval, until_tick-self.turn.tick))
        return self.turn

    def preflight(self, seat):
        """Static shape checks against the exact program selected for this seat.

        Omit paths, literal operands, XS function names and file contents from
        the local sources. A clean result does not imply runtime equivalence.
        """
        from .host import inspect, public_gaps
        from .host_services import Services

        if type(seat) is not int or seat not in self._scripts:
            raise ValueError("expected a script-controlled seat")
        program = self._policy(seat).ai.script
        data = inspect(program, service=Services)
        return dict(script=data["digest"], rules=data["rules"], operations=data["operations"],
                    xs_targets=len(data["xs_calls"]), gaps=public_gaps(data["gaps"]),
                    denied_resource_actions=data["operations"].get("action:up-cc-add-resource", 0))

    def object_fields(self, seat):
        """Inspect only the code actually loaded for this seat."""
        from .host import object_fields

        if type(seat) is not int or seat not in self._scripts:
            raise ValueError("expected a script-controlled seat")
        ai = self._policy(seat).ai
        return object_fields(ai.script, ai.catalog.constants | ai.constants)

    def preview_scan(self, seat, *, extra_contacts=(), goals=(), strategic=(), rules=()):
        """Read one upcoming PER scan without issuing orders or changing history.

        The referee may append *synthetic* public contacts for an isolated
        sensitivity check. This cannot replace a real contact or promote stale
        memory to sight. A returned intent has no receipt or completion claim.
        """
        return self.scan_probe(seat)(extra_contacts=extra_contacts, goals=goals,
                                     strategic=strategic, rules=rules)

    def scan_probe(self, seat):
        """Pin a pre-scan input and defer any computation until the caller needs it.

        Session.step commits new policy objects and frozen views. Keep the old
        pair locally, not a reference to the world or to the next seat state.
        The probe is for a referee, never a policy or a replay checkpoint.
        """
        if (type(seat) is not int or seat not in self._scripts
                or self.done or seat not in self._game.active):
            raise ValueError("expected an active script-controlled seat")
        controller = self._policy(seat)
        if self.turn.tick % controller.schedule.every:
            raise ValueError("not a scheduled PER scan")
        view = self.observe(seat)

        def read(*, extra_contacts=(), goals=(), strategic=(), rules=()):
            return ScriptMatch._preview(controller, view, extra_contacts, goals, strategic, rules)
        return read

    @staticmethod
    def _preview(controller, view, extra_contacts, goals, strategic, rules):
        from ..model import Contact
        from ..rules import number

        ai = controller.ai
        ids = {u.id for u in (*view.visible, *view.memory)}
        seen, remembered = [], []
        for u in extra_contacts:
            if (type(u) is not Contact or integer(u.id, 1) in ids
                    or type(u.owner) is not int or u.owner not in view.active_players
                    or u.owner == view.owner or not isinstance(u.kind, str) or u.kind not in ai.rules.types
                    or integer(u.tick) > view.tick or type(u.finished) is not bool
                    or number(u.hp) <= 0 or not ai.seat.grid.contains(u.pos)):
                raise ValueError("invalid or duplicate extra contact")
            ids.add(u.id)
            dest = seen if u.tick == view.tick else remembered
            dest.append(replace(u, pos=tuple(u.pos)))
        if seen or remembered:
            view = amended(view, visible=(*view.visible, *seen), memory=(*view.memory, *remembered))
        probe = deepcopy(controller)
        orders = tuple(probe(view))
        return dict(isolated=True, committed=False, extra_visible=len(seen),
                    extra_memory=len(remembered), orders=orders,
                    scan=ScriptMatch._summary(probe.ai, goals, strategic, rules))

    def scan_summary(self, seat, *, goals=(), strategic=(), rules=()):
        """Detached readings from the last committed scan of a scripted seat.

        The tick is the input time, even after a worker-only step. Values are
        post-scan, so a register overwritten more than once is only seen once.
        Counts of requested rules preserve repeated calls. No source or XS
        function text is returned to the caller. Never expose this to policies.
        """
        if type(seat) is not int or seat not in self._scripts:
            raise ValueError("expected a script-controlled seat")
        return self._summary(self._policy(seat).ai, goals, strategic, rules)

    @staticmethod
    def _summary(ai, goals, strategic, rules):
        registers = {}
        for key, indices, bank, lo, hi, default in (
                ("goals", goals, ai.goals, 1, 16000, -1),
                ("strategic", strategic, ai.strategic, 0, 511, 0)):
            out = registers[key] = {}
            for i in indices:
                if type(i) is not int or not lo <= i <= hi:
                    raise ValueError(f"invalid {key} register")
                out[i] = bank.get(i, default)
        hits = {}
        for i in rules:
            if type(i) is not int or not 0 <= i < len(ai.script.rules):
                raise ValueError("invalid rule index")
            hits[i] = 0
        if hits:
            for i in ai.fired:
                if i in hits:
                    hits[i] += 1
        return dict(tick=ai.last_view.tick if ai.last_view is not None else None,
                    hits=hits, xs_calls=ai.xs_calls, steps=ai.steps,
                    blocked=tuple(ai.blocked), **registers)

    def operation_counts(self, seat):
        """Aggregate counters for a referee, never projected onto another seat's view."""
        if type(seat) is not int or seat not in self._scripts:
            raise ValueError("expected a script-controlled seat")
        return dict(self._policy(seat).ai.state.counters)

    def approximation_counts(self, seat):
        """Detached diagnostics for the referee, outside the machine and report.

        Count actual approximation calls in committed scans, including loop
        probes. Do not extrapolate skipped passes or count preview scans.
        A first rule of None means a service before or after rule execution.
        """
        if type(seat) is not int or seat not in self._scripts:
            raise ValueError("expected a script-controlled seat")
        return deepcopy(self._policy(seat).approximations)

    def referee_battle(self):
        """World accounting and grouped projectile diagnostics, never a seat input.

        The ordinary script report remains stable. A piercing missile may
        generate several impacts. Shots still in flight at a cutoff stay
        unfinished. Loss values are unit costs, not a score.
        """
        from ..trajectory_report import report

        result = self._game.referee_report()
        # Session tracing is mandatory here. Do not present a truncated
        # recording as a zero-launch game.
        world = self._game._world
        if not world.trace or len(world.events) != sum(world.counts.values()):
            raise ValueError("incomplete match trace")
        data = report(world.events)
        result["trajectories"] = {
            "enabled": bool(world.systems and world.systems.projectiles),
            "global": data["global"], "owners": data["owners"], "complete": data["complete"],
            "issues": {k: len(v) if isinstance(v, list) else v for k, v in data["incomplete"].items()},
        }
        return result

    def report(self):
        """Aggregate, referee-only diagnostics. Never feed this to a seat."""
        game = self._game
        completed = {k: Counter() for k in self._scripts}
        for event in game._world.events:
            k, kind = event.get("owner"), event["event"]
            if k in completed and kind in ("trained", "constructed", "researched"):
                completed[k][kind+"/"+event.get("kind_name", event.get("item", ""))] += 1
        rows = {}
        for k in self._scripts:
            row = self._policy(k).report()
            view = game.observe(k)
            row.update(stock=view.stock, age=view.age, population=view.pop, completed=dict(completed[k]),
                       accounts={name: tuple(v) for name, v in game._world.players[k].totals.items()})
            rows[str(k)] = row
        diagnostics = {}
        if game._world.systems and game._world.systems.arrival:
            diagnostics["arrival"] = game._world.systems.arrival.state()
        return dict(schema="sim.per.match.v1", training_eligible=False, turn=asdict(game.turn), **diagnostics,
                    inputs=deepcopy(self._identity), input_digest=self._input_digest,
                    session_digest=game.checksum, scripts=rows)
