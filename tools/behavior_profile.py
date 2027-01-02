"""Offline-only behavior experiments on a pinned Studio match.

Run from a source checkout. No production loader, HTTP route or replay format
accepts these experiments. Even the unmodified control is a diagnostic run.
"""
from __future__ import annotations

from copy import copy, deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256

from sim import converted, match
from sim.per.host_controller import HostController
from sim.per.host_services import Services
from sim.reach import settings as access_settings
from sim.rules import digest
from sim.session import codec
from sim.studio import branch, scenes
from sim.studio.battle import Battle

VARIANTS = ("baseline", "navigation", "gather_access", "combined")
SCHEMA = "sim.research.behavior.v1"
_SCRIPT_FEATURES = {
    "script_water_move": "_worker_water_move",
    "script_farm_counts": "visible_spent_farms",
    "script_idle_farm_counts": "idle_farm_count",
    "script_spent_farm_search": "find_spent_farms",
    "script_farm_site_renewal": "exact_farm_site",
    "script_lumber_builders": "local_wood_builders",
    "script_groups": "prepare_groups",
    "script_priority_defaults": "target_priority",
    "script_gaia_counts": "gaia_comparison",
    "script_explored_counts": "explored_count",
    "script_focus_zero_status": "focus_zero_status",
    "script_enemy_population": "direct_population",
    "script_seen_unit_count": "remember_unit_handles",
}


def _opening(pair, variant):
    if type(variant) is not str or variant not in VARIANTS:
        raise ValueError(f"unknown behavior variant, choose one of {VARIANTS}")
    converted.verified("match", pair.rules, pair.options)
    if digest(pair.rules.export()) != pair.rules.fingerprint:
        raise ValueError("modified rules")
    book = deepcopy(pair.options)
    if "navigation" in book["systems"] or "gather_access" in book["economy"]:
        raise ValueError("this experiment needs the unmodified legacy switches")
    if variant in ("navigation", "combined"):
        book["systems"]["navigation"] = {}
    if variant in ("gather_access", "combined"):
        book["economy"]["gather_access"] = {}
    identity = dict(schema=SCHEMA, training_eligible=False, calibrated=False,
                    variant=variant, rules=pair.rules.fingerprint,
                    base_opening=digest(pair.options), opening=digest(book),
                    version=branch.version())
    return book, identity


def _gaia_limits(book, cfg):
    """Ceilings for a regular match, without a seed, layout, or live world.

    Only the registered skirmish generator has this contract. setup() emits
    each starting group once per seat. Extra forests and deposits may fail
    placement or be trimmed, never enlarged. New fields are player-owned.
    """
    from sim.landscape import _parse_config

    if book.get("wildlife") is not None or "wildlife" in book["systems"]:
        return ()
    seats = len(cfg.teams)
    caps = dict(wood=0, gold=0, stone=0)
    for row, group in zip(book["sites"], match.site_groups(book, book["sites"])):
        if row[0] in caps:
            caps[row[0]] += seats * len(group)
    if book.get("landscape"):
        gen = _parse_config(book["landscape"], seats)
        if gen.enabled:
            caps["wood"] += gen.forests.groves * gen.forests.max_size
            caps["gold"] += gen.minerals.gold * gen.minerals.cluster_size
            caps["stone"] += gen.minerals.stone * gen.minerals.cluster_size
    limits = {66: caps["gold"], 932: caps["gold"], 102: caps["stone"], 908: caps["stone"],
              349: caps["wood"], 915: caps["wood"]}
    # match.setup omits water sites on open maps even when a river
    # is carved. No generated landscape node is a fish.
    if cfg.terrain == "open":
        limits.update({53: 0, 905: 0, 933: 0})
    return tuple(sorted(limits.items()))


@dataclass(frozen=True)
class _Package:
    """Use the normal Studio seat validation, difficulty, timing and package loader."""

    package: object
    opening: dict

    def check_civ(self, civ):
        self.package.check_civ(civ)

    def bind(self, cfg, seat, difficulty, rules, *, book, **kw):
        catalog = self.package.catalog
        if catalog is not None and catalog.rules is not rules and (
                catalog.rules.fingerprint != rules.fingerprint or digest(catalog.rules.export()) != rules.fingerprint):
            raise ValueError("script catalog and match rules differ")
        policy, period, identity = self.package.bind(cfg, seat, difficulty, rules, book=self.opening, **kw)
        if self.opening.get("script_gaia_counts"):
            policy.gaia_limits = _gaia_limits(self.opening, cfg)
        return policy, period, identity


class _ResearchControllers(dict):
    """Deliberately outside the Studio state registry. Use freeze_research."""


class _ResearchBattle(Battle):
    def _decide(self, policy, view):
        if not self._identity.get("script_enemy_population") or view.owner not in self.s.scripts:
            return super()._decide(policy, view)
        # The referee projects only population. Keep World.observe, Studio,
        # non-scripted seats, private stock, unit types and fog unchanged.
        if (type(policy) is not HostController or not policy.allow_approximate
                or policy is not self.s.controllers[view.owner]
                or policy.support.book.get("script_enemy_population") is not True):
            raise ValueError("enemy population requires a bound research script")
        rows = tuple((p, self.world.players[p].pop) for p in view.active_players
                     if p != view.owner and p not in view.allies)
        return policy(view, population=(view.owner, view.tick, rows))

    @property
    def identity(self):
        return deepcopy(self._identity)

    @property
    def book(self):
        return deepcopy(self._book)

    def info(self):
        # A Studio replay would otherwise always claim the frozen BOOK digest.
        raise ValueError("research matches cannot be saved as Studio replays")

    def summary(self):
        return dict(super().summary(), research=self.identity, training_eligible=False)


def build_research(config, pair, *, variant, scripts=None, trace=True, independent_rally=False,
                   script_water_move=False, script_farm_counts=False, script_release_intent=False,
                   script_focus_zero_valid=False, posture=False, building_guard=False, reactions=False,
                   script_idle_farm_counts=False, script_spent_farm_search=False, script_farm_site_renewal=False,
                   script_lumber_builders=False, script_groups=False, script_priority_defaults=False,
                   script_gaia_counts=False, script_explored_counts=False, require_wall_access=False,
                   script_focus_zero_status=False, script_enemy_population=False, script_seen_unit_count=False,
                   return_fire=False, castle_retarget=False):
    """Return a fresh diagnostic Battle with a separately identified experimental opening.

    Validate the original config and original pair through Studio. Bind each
    external script once, to the derived opening. Rebuild the physical world
    and built-in policies from that same opening, with trace active from setup.
    """
    if type(config) is not dict or config.get("mode") != "match" or config.get("wildlife", False) is not False:
        raise ValueError("only regular matches without wildlife are supported")
    if type(trace) is not bool:
        raise ValueError("trace must be boolean")
    book, identity = _opening(pair, variant)
    options = dict(script_water_move=script_water_move, script_farm_counts=script_farm_counts,
                   script_idle_farm_counts=script_idle_farm_counts, script_spent_farm_search=script_spent_farm_search,
                   script_farm_site_renewal=script_farm_site_renewal, script_lumber_builders=script_lumber_builders,
                   script_groups=script_groups, script_priority_defaults=script_priority_defaults,
                   script_gaia_counts=script_gaia_counts, script_explored_counts=script_explored_counts,
                   script_focus_zero_status=script_focus_zero_status, script_enemy_population=script_enemy_population,
                   script_seen_unit_count=script_seen_unit_count)
    for name, enabled in options.items():
        if type(enabled) is not bool:
            raise ValueError(f"{name} must be boolean")
        if name in book:
            raise ValueError(f"expected a profile without {name}")
        if enabled:
            # A checkout missing a host change must not label a control as treated.
            if not callable(getattr(Services, _SCRIPT_FEATURES[name], None)):
                raise ValueError(f"this host does not implement {name}")
            book[name] = identity[name] = True
    if script_priority_defaults and not script_groups:
        raise ValueError("script_priority_defaults requires script_groups")
    if type(require_wall_access) is not bool:
        raise ValueError("require_wall_access must be boolean")
    if require_wall_access:
        construction = book["systems"]["construction"]
        if "require_wall_access" in construction:
            raise ValueError("expected the unmodified wall behavior")
        construction["require_wall_access"] = identity["require_wall_access"] = True
    if type(independent_rally) is not bool:
        raise ValueError("independent_rally must be boolean")
    if independent_rally:
        construction = book["systems"]["construction"]
        if "independent_rally" in construction:
            raise ValueError("expected the unmodified rally behavior")
        construction["independent_rally"] = True
        identity.update(independent_rally=True)
    if type(script_release_intent) is not bool:
        raise ValueError("script_release_intent must be boolean")
    if script_release_intent:
        if not callable(getattr(Services, "release_selected", None)):
            raise ValueError("this host does not implement script_release_intent")
        construction = book["systems"]["construction"]
        if "passenger_exits" in construction:
            raise ValueError("expected the unmodified passenger exit behavior")
        construction["passenger_exits"] = True
        identity["script_release_intent"] = True
    if any(type(x) is not bool for x in (script_focus_zero_valid, posture, building_guard, reactions,
                                         return_fire, castle_retarget)):
        raise ValueError("combat experiments require boolean switches")
    if return_fire and not posture:
        raise ValueError("return_fire requires posture")
    if castle_retarget and not building_guard:
        raise ValueError("castle_retarget requires building_guard")
    if "script_focus_zero_valid" in book or {"posture", "building_guard"} & book["systems"].keys():
        raise ValueError("expected a baseline without the combat experiments")
    if script_focus_zero_valid and script_focus_zero_status:
        raise ValueError("select one zero-focus experiment")
    if script_focus_zero_valid:
        book["script_focus_zero_valid"] = identity["script_focus_zero_valid"] = True
    for name, enabled in (("posture", posture), ("building_guard", building_guard)):
        if enabled:
            book["systems"][name] = {}
            identity[name] = True
    if return_fire:
        book["systems"]["posture"]["return_fire"] = identity["return_fire"] = True
    if castle_retarget:
        book["systems"]["building_guard"]["castle_retarget"] = identity["castle_retarget"] = True
    if reactions:
        if not posture or "projectiles" not in book["systems"] or "incoming" in book["systems"]:
            raise ValueError("reactions require explicit posture, existing projectiles and no incoming override")
        book["systems"]["incoming"] = dict(threats="damage", reactions=True)
        identity["reactions"] = True
    identity.update(opening=digest(book))
    packages = {key: _Package(package, book) for key, package in (scripts or {}).items()}
    scenario = scenes.build(config, pair, scripts=packages)
    if reactions and not scenario.scripts:
        raise ValueError("reactions require a script seat")
    if script_focus_zero_valid and not scenario.scripts:
        raise ValueError("focus experiment requires a script seat")
    if (any(options.values()) or script_release_intent) and not scenario.scripts:
        raise ValueError("script options require at least one script seat")
    world, policies = match.setup(scenario.configuration, seed=scenario.seed, rules=pair.rules,
                                  book=book, reverse=scenario.reverse, trace=trace)
    scenes.BUDGET.grid(world.grid.width, world.grid.height)
    policies.update({k: scenario.controllers[k] for k in scenario.scripts})
    if digest(book) != identity["opening"]:
        raise ValueError("opening changed during setup")
    scenario.world = world
    scenario.controllers = _ResearchControllers(policies)
    battle = _ResearchBattle(scenario)
    identity.update(trace=trace, config=digest(scenario.source), inputs=_inputs(battle, book))
    scenario.source["research"] = deepcopy(identity)
    battle._identity, battle._book = identity, book
    return battle


def _inputs(battle, book):
    # Production fingerprints sort JSON keys. Preserve actual iteration order
    # too, and bind the script settings (including labor and approximation).
    return codec.digest([battle.world.rules.export(), book, battle.s.scripts, branch.bindings(battle)])


@dataclass(frozen=True, slots=True)
class ResearchPoint:
    """A trusted diagnostic point. Deliberately incompatible with Studio Point."""

    tick: int
    state: str
    packed: bytes
    binding: str


_COMBAT_SYSTEMS = ("posture", "building_guard")


def _combat_settings(settings):
    # Dict equality alone accepts 1 for True. Preserve absent modules as well.
    return digest({key: settings[key] for key in (*_COMBAT_SYSTEMS, "incoming") if key in settings})


def validate_research(battle):
    """Validate the runtime inputs before using their identity in a diagnostic."""
    if not isinstance(battle, _ResearchBattle) or type(battle.s.controllers) is not _ResearchControllers:
        raise ValueError("expected a research battle")
    name = battle.identity
    config = dict(battle.s.source)
    claim = config.pop("research", None)
    book = battle.book
    if (name.get("schema") != SCHEMA or name.get("training_eligible") is not False
            or name.get("calibrated") is not False or claim != name or digest(claim) != digest(name)
            or name["version"] != branch.version()
            or name["config"] != digest(config) or name["opening"] != digest(book)
            or battle.world.systems.settings != book["systems"] or name["trace"] is not battle.world.trace):
        raise ValueError("research match inputs changed")
    # A raw world checksum cannot distinguish the two gather policies. Verify
    # that snapshots also carry the controller switches claimed in the identity.
    expected = access_settings(book["economy"])
    if getattr(battle.world.construction, "require_wall_access", False) is not name.get("require_wall_access", False):
        raise ValueError("research wall access setting changed")
    exits = name.get("script_release_intent", False)
    if getattr(battle.world.construction, "passenger_exits", False) is not exits:
        raise ValueError("research world settings changed")
    if any(book.get(key, False) is not name.get(key, False) for key in _SCRIPT_FEATURES):
        raise ValueError("research worker settings changed")
    incoming = book["systems"].get("incoming")
    module = battle.world.systems.incoming
    reactions = (incoming or {}).get("reactions", False)
    if (name.get("reactions", False) is not reactions
            or module is not battle.world.systems.modules.get("incoming")
            or (module is None) != (incoming is None)
            or module is not None and (module.reactions is not reactions
                                       or module.threat_mode != incoming.get("threats"))
            or reactions and (incoming != dict(threats="damage", reactions=True)
                              or not battle.world.systems.posture or not battle.world.systems.projectiles)):
        raise ValueError("research world reaction settings changed")
    combat = _combat_settings(book["systems"])
    focus = name.get("script_focus_zero_valid", False)
    if (any((key in battle.world.systems.modules) is not name.get(key, False) for key in _COMBAT_SYSTEMS)
            or _combat_settings(battle.world.systems.settings) != combat
            or book.get("script_focus_zero_valid", False) is not focus):
        raise ValueError("research combat settings changed")
    for module, key in (("posture", "return_fire"), ("building_guard", "castle_retarget")):
        bound = name.get(key, False)
        if (book["systems"].get(module, {}).get(key, False) is not bound
                or getattr(battle.world.systems.modules.get(module), key, False) is not bound):
            raise ValueError("research combat module settings changed")
    for seat, policy in battle.s.controllers.items():
        scripted = seat in battle.s.scripts
        governor = policy.support if scripted else policy
        if (governor.gather_access != expected
                or scripted and governor.book.get("script_focus_zero_valid", False) is not focus
                or _combat_settings(governor.book["systems"]) != combat
                or scripted and governor.book["systems"]["construction"].get("passenger_exits", False) is not exits
                or scripted and any(governor.book.get(key, False) is not name.get(key, False)
                                    for key in _SCRIPT_FEATURES)
                or scripted and policy.script_groups is not name.get("script_groups", False)
                or scripted and name.get("script_gaia_counts")
                and policy.gaia_limits != _gaia_limits(book, battle.s.configuration)
                or scripted and policy.independent_rally is not name.get("independent_rally", False)):
            raise ValueError("research controller settings changed")
    # The production binding also includes controller options. Keep the more
    # specific errors above before checking the combined input digest.
    if name["inputs"] != _inputs(battle, book):
        raise ValueError("research match inputs changed")
    return name


def _point_binding(battle, tick, state, packed):
    name = validate_research(battle)
    return digest([name, tick, state, sha256(packed).hexdigest()])


def _adapter(battle):
    # Pass an ordinary, private copy of the controller map to the state codec.
    # The copy lets restore validate its graph before changing the caller.
    raw = copy(battle)
    raw.s = replace(battle.s, controllers=dict(battle.s.controllers))
    return raw


def freeze_research(battle):
    """Record complete state and bind this point to this exact research case."""
    if battle.closed:
        raise ValueError("a finished or failed battle cannot be continued")
    point = branch.freeze(_adapter(battle))
    binding = _point_binding(battle, point.tick, point.state, point.blob)
    return ResearchPoint(point.tick, point.state, point.blob, binding)


def restore_research(point, fresh_battle):
    """Restore a trusted point from this experiment into a fresh matching battle."""
    if (type(point) is not ResearchPoint or type(point.tick) is not int or type(point.packed) is not bytes
            or fresh_battle.running or fresh_battle.closed
            or point.binding != _point_binding(fresh_battle, point.tick, point.state, point.packed)):
        raise ValueError("research point and match do not agree")
    raw = branch.restore(branch.Point(point.tick, point.state, point.packed), _adapter(fresh_battle))
    raw.s.controllers = _ResearchControllers(raw.s.controllers)
    if _point_binding(raw, point.tick, point.state, point.packed) != point.binding:
        raise ValueError("restored research inputs do not agree")
    fresh_battle.__dict__.update(vars(raw))
    return fresh_battle
