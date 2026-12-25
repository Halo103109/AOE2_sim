"""One stateful PER interpreter per seat. No World reference or implicit referee query."""
from __future__ import annotations

from collections import Counter
from copy import copy, deepcopy
from math import dist
import operator

from ..landscape import layout
from ..match import openings
from ..model import View
from ..rules import RESOURCES, Rules
from ..settlement import Governor, python_path
from .bindings import ABSENT, OUTBOX, Seat, bind
from .budget import Budget
from .language import Program, ScriptError
from .targeting import Targeting

COMPARE = {"==": operator.eq, "!=": operator.ne, ">=": operator.ge, "<=": operator.le,
           ">": operator.gt, "<": operator.lt}
RESOURCE = {r + "-amount": i for i, r in enumerate(RESOURCES)}


def checked(n):
    if not -(2**31) <= n < 2**31:
        raise OverflowError("signed 32-bit PER register overflow")
    return n


class Scan:
    """Register changes and orders commit together after a successful rule pass."""

    def __init__(self, controller, view):
        self.view = view
        self.seat = controller.seat
        self.support = controller.support
        self.names = controller.names
        self.civ = (view.civ or self.seat.civ).lower()
        self.civilizations = controller.civilizations
        self.goals = controller.goals.copy()
        self.strategic = controller.strategic.copy()
        self.timers = controller.timers.copy()
        self.disabled = controller.disabled.copy()
        self.active = frozenset(view.active_players or self.seat.starts)
        previous = controller.last_view
        if previous is not None and (previous.civ, previous.techs) == (view.civ, view.techs):
            self.profile = controller._profile
        else:
            # A seat can have a script-facing name on a neutral ruleset. Only the
            # observed simulation faction and upgrades may change the real prices.
            self.profile = controller.rules.profile(view.civ, view.techs)
        self.frame = Budget(self, view)
        self.duc = Targeting(self)
        self.outbox = []
        self.fired = []
        self.seconds = view.tick // view.hz
        self.contacts = Counter((c.owner, c.kind) for c in view.visible if c.finished)
        self.danger = any(
            self.frame.public_types[e.kind].attack and not self.frame.public_types[e.kind].gathers
            and dist(e.pos, self.seat.home) <= self.frame.opts["danger"] + self.frame.public_types[e.kind].reach
            for e in self.frame.enemies
        )

    def player(self, token):
        if token == "my-player-number":
            return self.view.owner
        if token in ("focus-player", "target-player"):
            token = self.strategic.get("sn-" + token + "-number", 0)
        return self.seat.players.get(token)

    def write(self, key, value):
        self.goals[key] = checked(value)

    def read(self, expr):
        source, _, key = expr
        if source == "g":
            return self.goals.get(key, 0)
        if source == "s":
            return self.strategic.get(key, 0)
        return key

    def compare(self, value, expr):
        return COMPARE[expr[1]](value, self.read(expr))

    def test(self, row):
        op, *a = row
        view, frame = self.view, self.frame
        if op in ("true", "false"):
            return op == "true"
        if op == "not":
            return not self.test(a[0])
        if op == "or":
            return self.test(a[0]) or self.test(a[1])
        if op == "and":
            return self.test(a[0]) and self.test(a[1])
        if op == "goal":
            return self.goals.get(a[0], 0) == a[1]
        if op == "up-compare-goal":
            return self.compare(self.goals.get(a[0], 0), a[1])
        if op == "strategic-number":
            return self.compare(self.strategic.get(a[0], 0), a[1])
        if op == "game-time":
            return self.compare(self.seconds, a[0])
        if op == "timer-triggered":
            return a[0] in self.timers and view.tick >= self.timers[a[0]]
        if op == "current-age":
            return self.compare(view.age - 1, a[0])
        if op == "civ-selected":
            if not self.civ:
                raise ScriptError("civ-selected requires a named civilization on the seat or view")
            return self.civ == self.civilizations.get(a[0], a[0])
        if op in RESOURCE:
            return self.compare(frame.budget[RESOURCE[op]], a[0])
        if op == "population":
            return self.compare(view.pop, a[0])
        if op == "military-population":
            return self.compare(frame.military, a[0])
        if op == "civilian-population":
            return self.compare(view.pop - frame.military, a[0])
        if op in ("population-headroom", "housing-headroom"):
            maximum = frame.cap if op == "population-headroom" else view.limit
            return self.compare(maximum - frame.used, a[0])
        if op.startswith(("unit-type-count", "building-type-count")):
            table = frame.items if op.endswith("-total") else frame.ready
            return self.compare(table[self.names[a[0]]], a[1])
        if op.startswith("can-"):
            return frame.can(op[4:], self.names[a[0]])
        if op == "research-completed":
            name = self.names[a[0]]
            spec = frame.techs.get(name)
            return name in view.techs or bool(spec and 0 < spec.new_age <= view.age)
        if op == "town-under-attack":
            return self.danger
        if op == "up-point-explored":
            return self.duc.sight(self.duc.point(a[0]))
        if op in ("taunt-detected", "players-tribute-memory"):
            return False
        p = self.player(a[0])
        if op == "player-number":
            return view.owner == p
        if op == "player-in-game":
            return p in self.active
        if op == "player-computer":
            return p in self.active and p not in self.seat.humans
        if op in ("players-stance", "stance-toward"):
            relation = "ally" if p in view.allies else "enemy"
            return p in self.active and relation == a[1]
        if op == "players-unit-type-count":
            name = self.names[a[1]]
            count = frame.ready[name] if p == view.owner else self.contacts[p, name]
            return p in self.active and self.compare(count, a[2])
        raise AssertionError(f"unhandled condition {op}")

    def apply(self, index, row):
        op, *a = row
        if op == "do-nothing":
            return
        if op == "set-goal":
            self.write(a[0], a[1])
        elif op == "set-strategic-number":
            self.strategic[a[0]] = a[1]
        elif op in ("up-modify-goal", "up-modify-sn"):
            table = self.goals if op == "up-modify-goal" else self.strategic
            old, value = table.get(a[0], 0), self.read(a[1])
            symbol = a[1][1]
            table[a[0]] = checked(value if symbol == "=" else old + value if symbol == "+" else old - value)
        elif op == "disable-self":
            self.disabled.add(index)
        elif op == "enable-timer":
            self.timers[a[0]] = self.view.tick + a[1] * self.view.hz
        elif op == "disable-timer":
            self.timers.pop(a[0], None)
        elif op == "up-get-fact":
            self.write(a[2], self.seconds if a[0] == 0 else self.frame.ready[self.names[a[1]]])
        elif op in ("train", "research", "build"):
            self.frame.request(op, self.names[a[0]])
        elif op in ABSENT:
            if op == "up-get-threat-data":
                for key in a:
                    self.write(key, -1)
            elif op == "up-find-player-flare":
                self.duc.write(a[1], (-1, -1))
            self.frame.failures.append((op, "", "no_event_channel"))
        elif op in OUTBOX:
            if op == "up-log-data":
                self.outbox.append((op, a[1], self.goals.get(a[3], 0)))
            elif op == "up-send-flare":
                self.outbox.append((op, self.duc.point(a[0])))
            else:
                self.outbox.append(row)
        else:
            self.duc.command(op, a)

    def run(self, program, auto_gather):
        for index, rule in enumerate(program.rules, 1):
            if index in self.disabled or not all(self.test(f) for f in rule.facts):
                continue
            self.fired.append(index)
            for action in rule.actions:
                self.apply(index, action)
        if auto_gather:
            self.frame.gather()
        return tuple(o for o in self.frame.sent.values() if o is not None)


class Controller:
    """Callable policy. Share immutable Programs, never one mutable controller across seats."""

    def __init__(self, program: Program, seat: Seat, *, rules=None, book=None, aliases=None, civilizations=None,
                 allow_partial=False, auto_gather=True):
        if not isinstance(program, Program) or not isinstance(seat, Seat):
            raise TypeError("expected compiled Program and public Seat")
        if type(allow_partial) is not bool or type(auto_gather) is not bool:
            raise ValueError("expected boolean capability and worker options")
        self.program, self.seat = program, seat
        self.rules = rules or Rules.load()
        self.names, self.coverage = bind(program, self.rules, aliases)
        self.civilizations = {str(k).lower(): str(v).lower() for k, v in (civilizations or {}).items()}
        if self.coverage.partial and not allow_partial:
            raise ScriptError(f"partial PER support requires allow_partial=True: {self.coverage}")
        self.auto_gather = auto_gather
        config = deepcopy(openings(book))
        # Keep the roles used by shared placement and gathering aligned with remapped names.
        if aliases:
            for role in ("worker", "fisher", "base", "house", "field", "port"):
                config[role] = aliases.get(config[role], config[role])
            config["depots"] = {r: aliases.get(name, name) for r, name in config["depots"].items()}
        # Only request construction sites and resource allocations from the shared helper.
        # Prevent its optional military reserve from supplying any independent strategy.
        config.setdefault("economy", {})["siege_reserve"] = False
        self.support = Governor(seat.grid.rows, self.rules, config, config["default"],
                                seat.home, (), seat.cap, seat.facing)
        self.name = "per-" + program.digest[:12]
        self.reset()

    def __deepcopy__(self, memo):
        # Program, bindings and last View are immutable and can be shared by forks.
        clone = copy(self)
        memo[id(self)] = clone
        for fixed in (self.program, self.names, self.coverage, self.last_view):
            memo[id(fixed)] = fixed
        clone.__dict__ = deepcopy(vars(self), memo)
        return clone

    def reset(self):
        self.goals, self.strategic, self.timers = {}, {}, {}
        self.disabled = set()
        self.fired = self.outbox = self.blocked = self._orders = ()
        self._profile = None
        self.last_view = None
        self.support.attempts = None

    def __call__(self, view: View):
        if not isinstance(view, View):
            raise TypeError("only a seat View is accepted")
        self.seat.check(view)
        if self.last_view is not None:
            if view.hz != self.last_view.hz or view.tick < self.last_view.tick:
                raise ValueError("time changed discontinuously; use reset() for a new game")
            if view.tick == self.last_view.tick:
                if view != self.last_view:
                    raise ValueError("a second different observation for the same tick is invalid")
                return self._orders
        python_path("controller:per-subset")
        scan = Scan(self, view)
        orders = scan.run(self.program, self.auto_gather)
        self.goals, self.strategic = scan.goals, scan.strategic
        self.timers, self.disabled = scan.timers, scan.disabled
        self.fired, self.outbox = tuple(scan.fired), tuple(scan.outbox)
        self.blocked = tuple(scan.frame.failures)
        self._profile = scan.profile
        scan.frame.commit(self.support)
        self.last_view, self._orders = view, orders
        return orders


def public_seat(config, owner, *, reverse=False, book=None, seed=0, numbers=None,
                humans=(), civ=""):
    """Bind using the same public map generator as match.setup, with no live-world access."""
    book = openings(book)
    terrain, starts, _ = layout(config, reverse, book, seed)
    # The seed determines the public terrain, never expose resource spawns
    # or the referee's dynamic obstacle layer to the script.
    book = dict(book, terrain_kind=config.terrain)
    if owner not in starts:
        raise ValueError("unknown seat in match")
    if config.civs and config.civs[owner-1]:
        faction = config.civs[owner-1]
        if civ and faction.lower() != civ.lower():
            raise ValueError("configured civilization differs from this match")
        civ = faction
    x = starts[owner][0]
    facing = 1 if x < terrain.width / 2 or (x == terrain.width / 2 and not reverse) else -1
    seat = Seat(owner, terrain.rows, starts, teams=dict(enumerate(config.teams, 1)),
                numbers=numbers, humans=humans, cap=config.cap, facing=facing, civ=civ)
    return seat, book


def for_match(program, config, owner, *, reverse=False, book=None, seed=0, numbers=None,
              humans=(), civ="", **options):
    seat, book = public_seat(config, owner, reverse=reverse, book=book, seed=seed,
                             numbers=numbers, humans=humans, civ=civ)
    return Controller(program, seat, book=book, **options)
