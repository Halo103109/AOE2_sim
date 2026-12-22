"""Static rules and public-player bindings, independent of a live World."""
from __future__ import annotations

from copy import copy, deepcopy
from dataclasses import dataclass
from types import MappingProxyType

from ..map import Grid
from ..rules import RESOURCES, integer
from .language import ScriptError


# A token is only an object ID in an object-typed operand. Never remap goal IDs.
UNITS = {
    "villager": "83 904 villager-class", "militia": "74", "scout": "448 scout-cavalry",
    "knight": "38", "spearman": "93", "pikeman": "358", "archer": "4", "crossbowman": "24",
    "skirmisher": "7", "elite_skirmisher": "6", "ram": "35 battering-ram",
    "galley": "539", "fire_ship": "529", "cannon_galleon": "420", "fishing_ship": "13",
    "transport": "545 transport-ship", "monk": "125", "flare": "274",
}
BUILDINGS = {
    "town_center": "109", "house": "70", "lumber_camp": "562", "mining_camp": "584",
    "farm": "50", "mill": "68", "barracks": "12", "stable": "101", "range": "87 archery-range",
    "workshop": "49 siege-workshop", "smith": "103 blacksmith", "market": "84", "dock": "45",
    "castle": "82", "tower": "79 watch-tower", "wall": "117 stone-wall", "monastery": "104",
}
TECHS = {
    "feudal": "feudal-age", "castle_age": "castle-age", "imperial": "imperial-age",
    "loom": "ri-loom", "horse_collar": "ri-horse-collar", "wheelbarrow": "ri-wheel-barrow",
    "double_bit_axe": "ri-double-bit-axe", "bow_saw": "ri-bow-saw", "bloodlines": "ri-bloodlines",
    "bodkin_arrow": "ri-bodkin-arrow", "pikes": "ri-pikeman", "crossbows": "ri-crossbow",
    "elite_skirm": "ri-elite-skirmisher", "forging": "ri-forging", "fletching": "ri-fletching",
}
DEFAULTS = {token: (role, name) for role, rows in (("unit", UNITS), ("building", BUILDINGS), ("tech", TECHS))
            for name, names in rows.items() for token in (*names.split(), name.replace("_", "-"), name)}
LABOR = tuple(f"sn-{r}-gatherer-percentage" for r in RESOURCES)
ACTIVE = frozenset((*LABOR, "sn-focus-player-number", "sn-target-player-number",
                    "sn-percent-attack-soldiers", "sn-minimum-attack-group-size",
                    "sn-maximum-attack-group-size", "sn-number-attack-groups",
                    "sn-enable-training-queue", "sn-enable-research-queue"))
ABSENT = frozenset(("taunt-detected", "players-tribute-memory", "up-find-player-flare",
                    "up-get-threat-data", "acknowledge-taunt", "clear-tribute-memory"))
OUTBOX = frozenset(("chat-to-player", "up-send-flare", "taunt", "up-log-data"))
APPROX = frozenset(("up-target-objects", "up-target-point", "up-get-point", "up-get-point-distance",
                    "up-lerp-tiles", "up-bound-point", "up-point-explored", "up-find-local",
                    "up-find-remote", "up-remove-objects", "up-clean-search", "town-under-attack",
                    "players-unit-type-count", "attack-now", "build", "can-build", "player-in-game"))


@dataclass(frozen=True, slots=True)
class Coverage:
    missing_objects: tuple[str, ...]
    missing_events: tuple[str, ...]
    stored_only: tuple[str, ...]
    local_output: tuple[str, ...]
    approximate: tuple[str, ...]

    @property
    def partial(self):
        return bool(self.missing_objects or self.missing_events or self.stored_only or self.local_output)


def bind(program, rules, aliases=None):
    overrides = {str(k).lower(): name for k, name in (aliases or {}).items()}
    names = rules.types.keys() | rules.techs.keys()
    if any(not isinstance(name, str) or name not in names for name in overrides.values()):
        raise ScriptError("object override must refer to a supplied type or technology")
    missing, mapping = set(), {}
    for role, token in sorted(program.objects):
        default_role, default = DEFAULTS.get(token, (None, token.replace("-", "_")))
        name = overrides.get(token, overrides.get(default, default))
        if name in rules.techs:
            actual = "tech"
        elif name in rules.types:
            actual = "building" if rules.types[name].footprint else "unit"
        else:
            if not default_role:
                raise ScriptError(f"unmapped {role} token {token!r}")
            actual = default_role
            missing.add(name)
        if actual != role and not (role == "object" and actual != "tech"):
            raise ScriptError(f"expected {role}, found {actual} for {token!r}")
        mapping[token] = name
    used = program.operations
    report = Coverage(tuple(sorted(missing)), tuple(sorted(used & ABSENT)), tuple(sorted(program.numbers - ACTIVE)),
                      tuple(sorted(used & OUTBOX)), tuple(sorted(used & APPROX)))
    return MappingProxyType(mapping), report


class Seat:
    """Static public layout only. Start coordinates use simulation IDs, numbers map PER to sim."""
    def __init__(self, owner, terrain, starts, *, teams=None, numbers=None, humans=(), cap=200, facing=1, civ=""):
        self.owner, self.cap = integer(owner, 1), integer(cap, 1)
        if not isinstance(civ, str):
            raise TypeError("expected a named civilization")
        self.civ = civ.lower()
        if type(facing) is not int or facing not in (-1, 1):
            raise ValueError("facing must be -1 or 1")
        self.facing = facing
        self.grid = Grid(tuple(terrain))
        starts = {integer(k, 1): tuple(v) for k, v in starts.items()}
        if owner not in starts or not all(self.grid.contains(p) for p in starts.values()):
            raise ValueError("a valid public starting point is required for each player")
        self.starts = MappingProxyType(starts)
        self.humans = frozenset(integer(p, 1) for p in humans)
        if not self.humans <= starts.keys():
            raise ValueError("unknown human seat")
        if numbers is None:
            numbers = {k: k for k in starts}
        forward = {integer(n, 1): integer(p, 1) for n, p in numbers.items()}
        if len(forward) != len(starts) or set(forward.values()) != set(starts):
            raise ValueError("player mapping must be a bijection onto the public roster")
        self.players = MappingProxyType(forward)
        self.ids = MappingProxyType({p: n for n, p in forward.items()})
        self.home = starts[owner]
        self.allies = None
        if teams is not None:
            if set(teams) != set(starts):
                raise ValueError("teams and roster disagree")
            for team in teams.values():
                if team is not None:
                    integer(team)
            self.allies = frozenset(p for p, t in teams.items() if p == owner or t is not None and t == teams[owner])

    def __deepcopy__(self, memo):
        # Public maps use immutable tuples and mapping proxies. Copy mutable Grid state.
        result = copy(self)
        memo[id(self)] = result
        result.grid = deepcopy(self.grid, memo)
        return result

    def check(self, view):
        if view.owner != self.owner:
            raise ValueError("controller belongs to another seat")
        if self.civ and getattr(view, "civ", "") and view.civ.lower() != self.civ:
            raise ValueError("configured civilization differs from observed civilization")
        if self.allies is not None:
            relations = getattr(view, "relations", None)
            expected = self.allies
            if relations and not relations.locked_teams:
                expected = expected.union(relations.alliances, dict(relations.truces))
            if frozenset(view.allies) != expected:
                raise ValueError("configured teams differ from observed allies")
        if (not set(view.allies) <= self.starts.keys()
                or not set(getattr(view, "active_players", ())) <= self.starts.keys()
                or any(x.owner not in self.starts for x in (*view.visible, *view.memory))):
            raise ValueError("observed player missing from public roster")
