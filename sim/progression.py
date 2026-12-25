"""Data-driven opening adaptation and prerequisite progression for arbitrary rule profiles.

Pure standard-library logic over immutable Rules, openings books and read-only seat Views.
No civilization names are hardcoded, no referee state is inspected, and inputs are never mutated.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from itertools import combinations
from math import comb

from .native.research import current as research_kernel
from .rules import FREE, RESOURCES, Cost, Rules, Spec, Tech, prerequisites, producers

__all__ = [
    "DependencyPlan",
    "age_techs",
    "next_actions",
    "next_age_plan",
    "plan_step",
    "plan_target",
    "prepare",
    "progression_enabled",
    "reachable_items",
]

_DEFAULT_START_COST_RATIO = 1.1
_DEFAULT_START_STAT_RATIO = 1.5
_MAX_COMBINATIONS = 64


@dataclass(frozen=True, slots=True)
class DependencyPlan:
    """Minimum-cost dependency chain (buildings and techs) to unlock a target."""

    target: str
    steps: tuple[str, ...]
    actionable: tuple[str, ...]
    cost: Cost
    seconds: float


def _has_extensions(rules: Rules) -> bool:
    return bool(
        rules.extended
        or any(
            item.requires_any or item.bypass_any or item.producers
            for item in (*rules.types.values(), *rules.techs.values())
        )
    )


def progression_enabled(rules: Rules, book: dict, civ: str = "") -> bool:
    """Return whether runtime progression guidance is enabled for this opening and rules."""
    cfg = book.get("progression")
    if cfg is not None:
        if not isinstance(cfg, dict) or set(cfg) - {"enabled"}:
            raise ValueError("invalid progression settings")
        if "enabled" in cfg:
            if type(cfg["enabled"]) is not bool:
                raise ValueError("expected boolean progression.enabled")
            return cfg["enabled"]
    return bool(civ) or _has_extensions(rules)


def _add_cost(a: Cost, b: Cost) -> Cost:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2], a[3] + b[3])


def _item(name: str, types: dict[str, Spec], techs: dict[str, Tech]):
    return types.get(name) or techs.get(name)


def _is_building(name: str, types: dict[str, Spec]) -> bool:
    spec = types.get(name)
    return bool(spec and spec.footprint > 0)


def _is_mobile(name: str, types: dict[str, Spec]) -> bool:
    spec = types.get(name)
    return bool(spec and spec.footprint == 0)


def _unfunded_penalty(
    cost: Cost,
    labor: tuple[int, ...] | list[int] | None,
    stock: Cost | None,
) -> int:
    """Count resources needed beyond available stock when that resource has zero labor weight."""
    if not labor:
        return 0
    have = stock or FREE
    return sum(
        1
        for i in range(len(RESOURCES))
        if cost[i] > 0 and labor[i] <= 0 and cost[i] > have[i]
    )


def _step_stats(
    steps: tuple[str, ...],
    types: dict[str, Spec],
    techs: dict[str, Tech],
) -> tuple[Cost, float]:
    total_cost = FREE
    total_seconds = 0.0
    for name in steps:
        obj = _item(name, types, techs)
        if obj is not None:
            total_cost = _add_cost(total_cost, obj.cost)
            total_seconds += obj.seconds
    return total_cost, total_seconds


def _merge_steps(*sequences: tuple[str, ...]) -> tuple[str, ...]:
    merged: list[str] = []
    seen: set[str] = set()
    for seq in sequences:
        for name in seq:
            if name not in seen:
                seen.add(name)
                merged.append(name)
    return tuple(merged)


def _score_steps(
    steps: tuple[str, ...],
    types: dict[str, Spec],
    techs: dict[str, Tech],
    *,
    labor=None,
    stock=None,
    prefer: frozenset[str] = frozenset(),
) -> tuple:
    total_cost, total_seconds = _step_stats(steps, types, techs)
    unfunded = _unfunded_penalty(total_cost, labor, stock)
    water_count = sum(
        1 for n in steps if n in types and types[n].medium == "water"
    )
    preferred_hits = sum(1 for n in steps if n in prefer)
    return (
        water_count,
        unfunded,
        sum(total_cost),
        -preferred_hits,
        len(steps),
        round(total_seconds, 6),
        steps,
    )


def _is_actionable_now(
    name: str,
    types: dict[str, Spec],
    techs: dict[str, Tech],
    aliases: dict[str, str],
    disabled: frozenset[str],
    complete: frozenset[str],
    pending: frozenset[str],
    completed_buildings: frozenset[str],
    current_age: int,
    allow_water: bool,
) -> bool:
    if name in disabled or name in aliases or name in complete or name in pending:
        return False
    if name in techs:
        tech = techs[name]
        if tech.age > current_age or (tech.new_age and tech.age != current_age):
            return False
        if not prerequisites(tech, complete, aliases):
            return False
        sites = producers(tech, aliases)
        return any(site in completed_buildings and site not in disabled for site in sites)
    spec = types.get(name)
    if spec is None or not spec.footprint:
        return False
    if spec.age > current_age:
        return False
    if not allow_water and spec.medium == "water":
        return False
    return prerequisites(spec, complete, aliases)


def _resolve_steps(
    target: str,
    types: dict[str, Spec],
    techs: dict[str, Tech],
    aliases: dict[str, str],
    disabled: frozenset[str],
    planned: frozenset[str],
    max_age: int,
    allow_water: bool,
    *,
    labor=None,
    stock=None,
    prefer: frozenset[str] = frozenset(),
    visiting: frozenset[str] = frozenset(),
    include_self: bool = True,
) -> tuple[str, ...] | None:
    """Resolve an ordered tuple of missing buildings/techs needed for target, or None."""
    name = aliases.get(target, target)
    if name in disabled or name in aliases:
        return None
    if name in visiting:
        return None

    is_tech = name in techs
    spec = None if is_tech else types.get(name)
    if not is_tech and spec is None:
        return None

    if is_tech:
        obj = techs[name]
        if name in planned:
            return ()
        if obj.age > max_age:
            return None
    else:
        obj = spec
        if obj.footprint > 0:
            if name in planned:
                return ()
            if obj.age > max_age or (not allow_water and obj.medium == "water"):
                return None
        else:
            # Mobile unit: we never emit the unit itself, only its producer and prerequisites.
            if obj.age > max_age or (not allow_water and obj.medium == "water"):
                return None

    next_visiting = visiting | {name}
    acc: tuple[str, ...] = ()

    # 1. Producer requirement for techs and mobile units.
    if is_tech or (spec is not None and spec.footprint == 0):
        sites = [s for s in producers(obj, aliases) if s not in disabled]
        if not sites:
            return None
        if not any(s in planned for s in sites):
            best_site_steps = None
            best_site_score = None
            for site in sites:
                site_steps = _resolve_steps(
                    site,
                    types,
                    techs,
                    aliases,
                    disabled,
                    planned,
                    max_age,
                    allow_water,
                    labor=labor,
                    stock=stock,
                    prefer=prefer,
                    visiting=next_visiting,
                )
                if site_steps is None:
                    continue
                score = _score_steps(site_steps, types, techs, labor=labor, stock=stock, prefer=prefer)
                if best_site_score is None or score < best_site_score:
                    best_site_score = score
                    best_site_steps = site_steps
            if best_site_steps is None:
                return None
            acc = _merge_steps(acc, best_site_steps)

    # 2. Fixed requirements (all must be satisfied).
    for req in obj.requires:
        req_name = aliases.get(req, req)
        if req_name in planned or req_name in acc:
            continue
        req_steps = _resolve_steps(
            req_name,
            types,
            techs,
            aliases,
            disabled,
            planned | frozenset(acc),
            max_age,
            allow_water,
            labor=labor,
            stock=stock,
            prefer=prefer,
            visiting=next_visiting,
        )
        if req_steps is None:
            return None
        acc = _merge_steps(acc, req_steps)

    # 3. Distinct requires_any / min_required or bypass_any.
    if obj.requires_any:
        covered = planned | frozenset(acc)
        bypasses = tuple(dict.fromkeys(aliases.get(n, n) for n in obj.bypass_any))
        options = tuple(dict.fromkeys(aliases.get(n, n) for n in obj.requires_any))
        already_bypassed = any(b in covered for b in bypasses)
        already_options = {o for o in options if o in covered}
        deficit = obj.min_required - len(already_options)

        if not already_bypassed and deficit > 0:
            candidate_bundles: list[tuple[str, ...]] = []

            # Option family A: choose `deficit` distinct reachable items from requires_any.
            rem_resolved: list[tuple[str, tuple[str, ...]]] = []
            for opt in options:
                if opt in already_options or opt in disabled:
                    continue
                opt_steps = _resolve_steps(
                    opt,
                    types,
                    techs,
                    aliases,
                    disabled,
                    covered,
                    max_age,
                    allow_water,
                    labor=labor,
                    stock=stock,
                    prefer=prefer,
                    visiting=next_visiting,
                )
                if opt_steps is not None:
                    rem_resolved.append((opt, opt_steps))

            if len(rem_resolved) >= deficit:
                if comb(len(rem_resolved), deficit) <= _MAX_COMBINATIONS:
                    for group in combinations(rem_resolved, deficit):
                        bundle = _merge_steps(*(steps for _, steps in group))
                        candidate_bundles.append(bundle)
                else:
                    # Greedy fallback for unusually large option sets.
                    chosen_steps: tuple[str, ...] = ()
                    remaining = list(rem_resolved)
                    for _ in range(deficit):
                        best_idx = min(
                            range(len(remaining)),
                            key=lambda idx: _score_steps(
                                _merge_steps(chosen_steps, remaining[idx][1]),
                                types,
                                techs,
                                labor=labor,
                                stock=stock,
                                prefer=prefer,
                            ),
                        )
                        _, picked = remaining.pop(best_idx)
                        chosen_steps = _merge_steps(chosen_steps, picked)
                    candidate_bundles.append(chosen_steps)

            # Option family B: choose any single reachable item from bypass_any.
            for bypass in bypasses:
                if bypass in disabled:
                    continue
                bypass_steps = _resolve_steps(
                    bypass,
                    types,
                    techs,
                    aliases,
                    disabled,
                    covered,
                    max_age,
                    allow_water,
                    labor=labor,
                    stock=stock,
                    prefer=prefer,
                    visiting=next_visiting,
                )
                if bypass_steps is not None:
                    candidate_bundles.append(bypass_steps)

            if not candidate_bundles:
                return None

            best_bundle = min(
                candidate_bundles,
                key=lambda b: _score_steps(
                    _merge_steps(acc, b),
                    types,
                    techs,
                    labor=labor,
                    stock=stock,
                    prefer=prefer,
                ),
            )
            acc = _merge_steps(acc, best_bundle)

    if include_self and (is_tech or (spec is not None and spec.footprint > 0)):
        acc = _merge_steps(acc, (name,))
    return acc


def plan_target(
    target: str,
    rules: Rules,
    *,
    civ: str = "",
    researched: tuple[str, ...] = (),
    disabled: tuple[str, ...] | frozenset[str] = (),
    complete: tuple[str, ...] | set[str] | frozenset[str] = (),
    pending: tuple[str, ...] | set[str] | frozenset[str] = (),
    max_age: int = 1,
    allow_water: bool = True,
    labor=None,
    stock: Cost | None = None,
    prefer: tuple[str, ...] | set[str] | frozenset[str] = (),
) -> DependencyPlan | None:
    """Resolve the minimum-cost reachable prerequisite chain to unlock `target` by `max_age`."""
    types, techs, _, _, aliases, profile_disabled = rules.profile(civ, researched)
    all_disabled = profile_disabled | frozenset(disabled)
    comp = frozenset(complete) | frozenset(researched)
    pend = frozenset(pending)
    planned = comp | pend
    completed_buildings = frozenset(n for n in comp if _is_building(n, types))

    resolved_target = aliases.get(target, target)
    steps = _resolve_steps(
        resolved_target,
        types,
        techs,
        aliases,
        all_disabled,
        planned,
        max_age,
        allow_water,
        labor=labor,
        stock=stock,
        prefer=frozenset(prefer),
    )
    if steps is None:
        return None
    actionable = tuple(
        s
        for s in steps
        if _is_actionable_now(
            s,
            types,
            techs,
            aliases,
            all_disabled,
            comp,
            pend,
            completed_buildings,
            max_age,
            allow_water,
        )
    )
    total_cost, total_seconds = _step_stats(steps, types, techs)
    return DependencyPlan(resolved_target, steps, actionable, total_cost, total_seconds)


def age_techs(
    rules: Rules,
    age: int,
    *,
    civ: str = "",
    researched: tuple[str, ...] = (),
    disabled: tuple[str, ...] | frozenset[str] = (),
) -> tuple[Tech, ...]:
    """Return enabled technologies that advance from `age` to `age + 1` in deterministic order."""
    _, techs, _, _, aliases, profile_disabled = rules.profile(civ, researched)
    all_disabled = profile_disabled | frozenset(disabled)
    matches = [
        tech
        for name, tech in sorted(techs.items())
        if tech.new_age == age + 1
        and tech.age == age
        and name not in all_disabled
        and name not in aliases
    ]
    return tuple(matches)


def reachable_items(
    rules: Rules,
    civ: str = "",
    *,
    max_age: int | None = None,
    allow_water: bool = True,
    base: str = "town_center",
    start: tuple[str, ...] = (),
) -> frozenset[str]:
    """Fixed-point set of all types and technologies reachable for `civ` under `rules`."""
    types, techs, _, _, aliases, disabled = rules.profile(civ)
    resolved_base = aliases.get(base, base)
    known: set[str] = set()
    if resolved_base in types and resolved_base not in disabled:
        known.add(resolved_base)
    for item in start:
        resolved = aliases.get(item, item)
        if resolved in types and resolved not in disabled:
            known.add(resolved)

    kernel = research_kernel()
    if kernel is not None:
        native = kernel.reach(rules, aliases, disabled, known, max_age, allow_water)
        if native is not None:
            return native

    current_max_age = 1 if max_age is None else max_age
    cap_age = max_age

    # Track techs whose conversions can unlock upgraded units.
    active_aliases = dict(aliases)

    changed = True
    while changed:
        changed = False
        # Buildings can be constructed if enabled, within age, terrain-allowed, and prerequisites met.
        for name, spec in types.items():
            if name in known or name in disabled or name in active_aliases:
                continue
            if spec.age > current_max_age:
                continue
            if not allow_water and spec.medium == "water":
                continue
            if spec.footprint > 0:
                if prerequisites(spec, known, active_aliases):
                    known.add(name)
                    changed = True
            else:
                sites = producers(spec, active_aliases)
                if any(s in known and s not in disabled for s in sites) and prerequisites(
                    spec, known, active_aliases
                ):
                    known.add(name)
                    changed = True

        for name, tech in techs.items():
            if name in known or name in disabled or name in active_aliases:
                continue
            if tech.age > current_max_age:
                continue
            sites = producers(tech, active_aliases)
            if any(s in known and s not in disabled for s in sites) and prerequisites(
                tech, known, active_aliases
            ):
                known.add(name)
                changed = True
                if tech.new_age and (cap_age is None or tech.new_age <= cap_age):
                    if tech.new_age > current_max_age:
                        current_max_age = tech.new_age

    return frozenset(known)


def _reachable_at_age(
    rules: Rules,
    civ: str,
    target_age: int,
    *,
    allow_water: bool,
    base: str,
) -> frozenset[str]:
    """Fixed-point set of items producible assuming the seat is already at `target_age`."""
    return reachable_items(
        rules,
        civ,
        max_age=target_age,
        allow_water=allow_water,
        base=base,
    )


def _fallback_list(fallbacks: dict, section: str, key: str) -> tuple[bool, tuple[str, ...]]:
    """Return (explicitly_configured, candidate_names) from optional book['fallbacks']."""
    if not isinstance(fallbacks, dict):
        return False, ()
    group = fallbacks.get(section)
    if not isinstance(group, dict) or key not in group:
        return False, ()
    raw = group[key]
    if raw is None or raw == "":
        return True, ()
    if isinstance(raw, str):
        return True, (raw,)
    if isinstance(raw, (list, tuple)):
        return True, tuple(x for x in raw if isinstance(x, str) and x)
    return True, ()


def _find_depot_candidate(
    resource: str,
    orig_name: str,
    types: dict[str, Spec],
    supplies: dict[str, tuple[str, int]],
    aliases: dict[str, str],
    disabled: frozenset[str],
    reachable: frozenset[str],
    base_name: str,
    fallbacks: dict,
) -> str | None:
    def valid(cand: str) -> bool:
        spec = types.get(cand)
        return bool(
            spec
            and cand not in disabled
            and cand not in aliases
            and cand in reachable
            and cand != base_name
            and cand not in supplies
            and spec.footprint > 0
            and spec.medium == "land"
            and resource in spec.accepts
        )

    for section, key in (("depots", resource), ("types", orig_name)):
        configured, cands = _fallback_list(fallbacks, section, key)
        if configured:
            for raw in cands:
                resolved = aliases.get(raw, raw)
                if valid(resolved):
                    return resolved
            if section == "depots":
                return None

    options = [name for name in types if valid(name)]
    if not options:
        return None
    return min(
        options,
        key=lambda n: (
            types[n].age,
            sum(types[n].cost),
            types[n].footprint,
            round(types[n].seconds, 6),
            n,
        ),
    )


def _find_house_candidate(
    orig_name: str,
    types: dict[str, Spec],
    supplies: dict[str, tuple[str, int]],
    aliases: dict[str, str],
    disabled: frozenset[str],
    reachable: frozenset[str],
    base_name: str,
    free_housing: bool,
    fallbacks: dict,
) -> str:
    def valid_non_base(cand: str) -> bool:
        spec = types.get(cand)
        return bool(
            spec
            and cand not in disabled
            and cand not in aliases
            and cand in reachable
            and cand != base_name
            and cand not in supplies
            and spec.footprint > 0
            and spec.medium == "land"
            and spec.housing > 0
        )

    configured, cands = _fallback_list(fallbacks, "types", orig_name)
    if configured:
        for raw in cands:
            resolved = aliases.get(raw, raw)
            if valid_non_base(resolved):
                return resolved

    options = [name for name in types if valid_non_base(name)]
    if options:
        return min(
            options,
            key=lambda n: (
                types[n].age,
                sum(types[n].cost),
                types[n].footprint,
                n,
            ),
        )
    # No dedicated non-base house exists (e.g. free_housing civ with disabled house).
    # Keep a valid enabled building name so match._validate passes without referencing disabled types.
    if base_name in types and base_name not in disabled and (free_housing or types[base_name].housing > 0):
        return base_name
    return orig_name


def _start_candidate_safe(
    orig: Spec,
    cand: Spec,
    *,
    cost_ratio: float,
    max_age: int,
) -> bool:
    """Reject expensive or higher-tier starting replacements so civs are never gifted strong units."""
    if cand.medium != orig.medium or bool(cand.footprint) != bool(orig.footprint):
        return False
    if bool(cand.gathers) != bool(orig.gathers) or cand.transport != orig.transport:
        return False
    if orig.group != "siege" and cand.group == "siege":
        return False
    if cand.age > max_age:
        return False
    if cand.pop > orig.pop:
        return False
    orig_cost = sum(orig.cost)
    if orig_cost > 0 and sum(cand.cost) > orig_cost * cost_ratio + 1e-9:
        return False
    if orig.hp > 0 and cand.hp > orig.hp * _DEFAULT_START_STAT_RATIO + 1e-9:
        return False
    if orig.attack > 0 and cand.attack > orig.attack * _DEFAULT_START_STAT_RATIO + 1e-9:
        return False
    return True


def _find_start_fallback(
    orig_name: str,
    types: dict[str, Spec],
    aliases: dict[str, str],
    disabled: frozenset[str],
    reachable: frozenset[str],
    fallbacks: dict,
) -> str | None:
    orig = types.get(orig_name)
    if orig is None:
        return None
    cost_ratio = float(fallbacks.get("start_cost_ratio", _DEFAULT_START_COST_RATIO)) if isinstance(fallbacks, dict) else _DEFAULT_START_COST_RATIO
    max_age = int(fallbacks.get("start_max_age", orig.age)) if isinstance(fallbacks, dict) else orig.age

    def eligible(cand_name: str, *, require_recon: bool) -> bool:
        cand = types.get(cand_name)
        if cand is None or cand_name in disabled or cand_name in aliases:
            return False
        if not _start_candidate_safe(orig, cand, cost_ratio=cost_ratio, max_age=max_age):
            return False
        if require_recon:
            if cand_name not in reachable:
                return False
            if cand.requires or cand.requires_any:
                return False
            if orig.attack > 0 and cand.attack <= 0:
                return False
            # Auto-discovery only picks a genuine recon/same-group peer, never random infantry/archers.
            same_group = cand.group == orig.group
            recon_like = cand.speed > 1.05 or cand.sight > 7
            if not (same_group or recon_like):
                return False
        else:
            # Explicit fallback still must be enabled and not require a disabled producer (if any).
            if (cand.producer or cand.producers) and cand_name not in reachable:
                return False
        return True

    def auto_eligible(cand_name: str) -> bool:
        cand = types.get(cand_name)
        if cand is None or cand_name in disabled or cand_name in aliases:
            return False
        if not _start_candidate_safe(orig, cand, cost_ratio=cost_ratio, max_age=max_age):
            return False
        if (cand.producer or cand.producers) and cand_name not in reachable:
            return False
        if cand.requires or cand.requires_any:
            return False
        if orig.attack > 0 and cand.attack <= 0:
            return False
        same_group = cand.group == orig.group
        recon_like = cand.speed > 1.05 or cand.sight > 7
        return same_group or recon_like

    for section in ("start", "types"):
        configured, cands = _fallback_list(fallbacks, section, orig_name)
        if configured:
            for raw in cands:
                resolved = aliases.get(raw, raw)
                if eligible(resolved, require_recon=False):
                    return resolved
            return None

    auto = [n for n in types if auto_eligible(n)]

    if not auto:
        return None
    return min(
        auto,
        key=lambda n: (
            types[n].group != orig.group,
            -types[n].sight,
            -types[n].speed,
            types[n].age,
            sum(types[n].cost),
            n,
        ),
    )


def _predecessor_map(techs: dict[str, Tech]) -> dict[str, list[str]]:
    """Map upgraded unit name -> list of base unit names that convert into it."""
    preds: dict[str, list[str]] = {}
    for tech in techs.values():
        for before, after in tech.upgrades:
            preds.setdefault(after, []).append(before)
    return preds


def _find_roster_fallback(
    orig_name: str,
    medium: str,
    age: int,
    types: dict[str, Spec],
    techs: dict[str, Tech],
    aliases: dict[str, str],
    disabled: frozenset[str],
    reachable: frozenset[str],
    preds: dict[str, list[str]],
    fallbacks: dict,
    *,
    allow_auto_any: bool,
) -> str | None:
    def valid(cand_name: str) -> bool:
        spec = types.get(cand_name)
        return bool(
            spec
            and cand_name not in disabled
            and cand_name not in aliases
            and cand_name in reachable
            and spec.footprint == 0
            and spec.medium == medium
            and not spec.gathers
            and spec.speed > 0
            and spec.attack > 0
            and spec.age <= age
        )

    # 1. Explicit configured fallback.
    for section in ("roster", "types"):
        configured, cands = _fallback_list(fallbacks, section, orig_name)
        if configured:
            for raw in cands:
                resolved = aliases.get(raw, raw)
                if valid(resolved):
                    return resolved
            return None

    # 2. Pre-upgrade ancestor along the same upgrade line (e.g. war_galley -> galley).
    visited = {orig_name}
    queue = list(preds.get(orig_name, ()))
    while queue:
        prior = queue.pop(0)
        resolved = aliases.get(prior, prior)
        if resolved in visited:
            continue
        visited.add(resolved)
        if valid(resolved):
            return resolved
        queue.extend(preds.get(resolved, ()))

    if not allow_auto_any:
        return None

    # 3. Auto-fill when a previously non-empty roster would otherwise become completely empty.
    orig = types.get(orig_name)
    candidates = [n for n in types if valid(n)]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda n: (
            orig is not None and types[n].group != orig.group,
            types[n].group == "siege" and (orig is None or orig.group != "siege"),
            -types[n].age,
            bool(types[n].requires or types[n].requires_any),
            sum(types[n].cost),
            n,
        ),
    )


def _best_age_plan(
    age: int,
    types: dict[str, Spec],
    techs: dict[str, Tech],
    aliases: dict[str, str],
    disabled: frozenset[str],
    planned: frozenset[str],
    allow_water: bool,
    *,
    labor=None,
    stock=None,
    prefer: frozenset[str] = frozenset(),
) -> tuple[Tech, tuple[str, ...]] | None:
    best: tuple[tuple, Tech, tuple[str, ...]] | None = None
    for name, tech in sorted(techs.items()):
        if tech.new_age != age + 1 or tech.age != age:
            continue
        if name in aliases or name in disabled:
            continue
        # Only count the prerequisites + producer steps (excluding the age tech itself for scoring).
        steps = _resolve_steps(
            name,
            types,
            techs,
            aliases,
            disabled,
            planned,
            age,
            allow_water,
            labor=labor,
            stock=stock,
            prefer=prefer,
            include_self=False,
        )
        if steps is None:
            continue
        score = (
            *_score_steps(steps, types, techs, labor=labor, stock=stock, prefer=prefer),
            sum(tech.cost),
            round(tech.seconds, 6),
            name,
        )
        if best is None or score < best[0]:
            best = (score, tech, steps)
    if best is None:
        return None
    return best[1], best[2]


def prepare(rules: Rules, book: dict, civ: str = "") -> dict:
    """Return a deep-copied opening book adapted to execute cleanly for `civ` under `rules`.

    Never modifies `book` or `rules`. Preserves legacy configuration verbatim when no
    civilization is selected and `rules` uses no rule extensions.
    """
    if not isinstance(book, dict):
        raise ValueError("expected an openings dictionary")
    if civ is None:
        civ = ""
    if not isinstance(civ, str):
        raise ValueError("civilization must be a string")

    adapted = deepcopy(book)
    if not civ and not _has_extensions(rules):
        return adapted

    types, techs, _, supplies, aliases, disabled = rules.profile(civ)
    faction = rules.civilizations.get(civ) if civ else None
    free_housing = bool(faction and faction.free_housing)
    fallbacks = adapted.get("fallbacks", {}) if isinstance(adapted.get("fallbacks"), dict) else {}

    ages_count = len(adapted["labor"])
    max_book_age = max(ages_count, 1)

    # 1. Resolve base first (needed as seed for reachability).
    orig_base = adapted["base"]
    base_name = aliases.get(orig_base, orig_base)
    if base_name in disabled or base_name not in types:
        configured, cands = _fallback_list(fallbacks, "types", orig_base)
        found = None
        if configured:
            for raw in cands:
                resolved = aliases.get(raw, raw)
                if resolved in types and resolved not in disabled and types[resolved].footprint > 0:
                    found = resolved
                    break
        if found is None:
            base_cands = [
                n
                for n, s in types.items()
                if n not in disabled
                and n not in aliases
                and s.footprint > 0
                and s.medium == "land"
                and n not in supplies
            ]
            if base_cands:
                found = min(
                    base_cands,
                    key=lambda n: (-len(types[n].accepts), -types[n].housing, types[n].age, n),
                )
        if found is None:
            raise ValueError(f"no enabled base building available for {civ!r}")
        base_name = found
    adapted["base"] = base_name

    # Compute reachability snapshots per age (land-only and with-water).
    reach_land_by_age = {
        a: _reachable_at_age(rules, civ, a, allow_water=False, base=base_name)
        for a in range(1, max_book_age + 1)
    }
    reach_all_by_age = {
        a: _reachable_at_age(rules, civ, a, allow_water=True, base=base_name)
        for a in range(1, max_book_age + 1)
    }
    reach_land_max = reach_land_by_age[max_book_age]
    reach_all_max = reach_all_by_age[max_book_age]

    # 2. Resolve worker, port, fisher, field, house.
    orig_worker = adapted["worker"]
    worker_name = aliases.get(orig_worker, orig_worker)
    if worker_name in disabled or worker_name not in reach_land_max:
        configured, cands = _fallback_list(fallbacks, "types", orig_worker)
        found = None
        if configured:
            for raw in cands:
                resolved = aliases.get(raw, raw)
                if resolved in reach_land_max and types[resolved].gathers and types[resolved].medium == "land":
                    found = resolved
                    break
        if found is None:
            worker_cands = [
                n
                for n in reach_land_max
                if n in types and types[n].footprint == 0 and types[n].medium == "land" and types[n].gathers
            ]
            if worker_cands:
                found = min(
                    worker_cands,
                    key=lambda n: (-len(types[n].gathers), types[n].age, sum(types[n].cost), n),
                )
        if found is not None:
            worker_name = found
    adapted["worker"] = worker_name

    orig_port = adapted["port"]
    port_name = aliases.get(orig_port, orig_port)
    if port_name in disabled or port_name not in reach_all_max:
        configured, cands = _fallback_list(fallbacks, "types", orig_port)
        found = None
        if configured:
            for raw in cands:
                resolved = aliases.get(raw, raw)
                if resolved in reach_all_max and _is_building(resolved, types) and types[resolved].medium == "water":
                    found = resolved
                    break
        if found is None:
            port_cands = [
                n
                for n in reach_all_max
                if n in types and types[n].footprint > 0 and types[n].medium == "water"
            ]
            if port_cands:
                found = min(port_cands, key=lambda n: (types[n].age, sum(types[n].cost), n))
        if found is not None:
            port_name = found
    adapted["port"] = port_name

    orig_fisher = adapted["fisher"]
    fisher_name = aliases.get(orig_fisher, orig_fisher)
    fisher_ok = fisher_name not in disabled and fisher_name in reach_all_max
    if not fisher_ok:
        configured, cands = _fallback_list(fallbacks, "types", orig_fisher)
        found = None
        if configured:
            for raw in cands:
                resolved = aliases.get(raw, raw)
                if resolved in reach_all_max and _is_mobile(resolved, types) and types[resolved].medium == "water" and types[resolved].gathers:
                    found = resolved
                    break
        if found is None:
            fisher_cands = [
                n
                for n in reach_all_max
                if n in types and types[n].footprint == 0 and types[n].medium == "water" and types[n].gathers
            ]
            if fisher_cands:
                found = min(fisher_cands, key=lambda n: (types[n].age, sum(types[n].cost), n))
        if found is not None:
            fisher_name = found
            fisher_ok = True
    adapted["fisher"] = fisher_name

    orig_field = adapted["field"]
    field_name = aliases.get(orig_field, orig_field)
    if field_name in disabled or field_name not in reach_land_max or field_name not in supplies:
        configured, cands = _fallback_list(fallbacks, "types", orig_field)
        found = None
        if configured:
            for raw in cands:
                resolved = aliases.get(raw, raw)
                if resolved in reach_land_max and resolved in supplies and supplies[resolved][0] == "food":
                    found = resolved
                    break
        if found is None:
            field_cands = [
                n
                for n in reach_land_max
                if n in supplies
                and supplies[n][0] == "food"
                and n in types
                and types[n].footprint > 0
                and types[n].medium == "land"
            ]
            if field_cands:
                found = min(field_cands, key=lambda n: (types[n].age, sum(types[n].cost), n))
        if found is not None:
            field_name = found
    adapted["field"] = field_name

    orig_house = adapted["house"]
    house_name = aliases.get(orig_house, orig_house)
    if house_name in disabled or house_name not in reach_land_max:
        house_name = _find_house_candidate(
            orig_house,
            types,
            supplies,
            aliases,
            disabled,
            reach_land_max,
            base_name,
            free_housing,
            fallbacks,
        )
    adapted["house"] = house_name

    # 3. Resolve depots (including different-footprint drop-off buildings and stone/wood/gold coverage).
    depot_substitutions: dict[str, list[str]] = {}
    new_depots: dict[str, str] = {}
    for resource, orig_depot in adapted["depots"].items():
        resolved = aliases.get(orig_depot, orig_depot)
        valid_existing = (
            resolved not in disabled
            and resolved in reach_land_max
            and _is_building(resolved, types)
            and types[resolved].medium == "land"
            and resource in types[resolved].accepts
        )
        if valid_existing:
            new_depots[resource] = resolved
            if resolved != orig_depot:
                subs = depot_substitutions.setdefault(orig_depot, [])
                if resolved not in subs:
                    subs.append(resolved)
        else:
            cand = _find_depot_candidate(
                resource,
                orig_depot,
                types,
                supplies,
                aliases,
                disabled,
                reach_land_max,
                base_name,
                fallbacks,
            )
            if cand is not None:
                new_depots[resource] = cand
                subs = depot_substitutions.setdefault(orig_depot, [])
                if cand not in subs:
                    subs.append(cand)
    for resource in RESOURCES:
        if resource in new_depots:
            continue
        configured, cands = _fallback_list(fallbacks, "depots", resource)
        if configured:
            for raw in cands:
                resolved = aliases.get(raw, raw)
                spec = types.get(resolved)
                if (
                    spec
                    and resolved not in disabled
                    and resolved not in aliases
                    and resolved in reach_land_max
                    and resolved != base_name
                    and resolved not in supplies
                    and spec.footprint > 0
                    and spec.medium == "land"
                    and resource in spec.accepts
                ):
                    new_depots[resource] = resolved
                    break
            continue
        shared = next(
            (d for d in new_depots.values() if resource in types[d].accepts),
            None,
        )
        if shared is not None:
            new_depots[resource] = shared
        else:
            cand = _find_depot_candidate(
                resource,
                "",
                types,
                supplies,
                aliases,
                disabled,
                reach_land_max,
                base_name,
                fallbacks,
            )
            if cand is not None:
                new_depots[resource] = cand
    adapted["depots"] = new_depots

    # 4. Resolve starting entities (disabled scout fallback / cost guard / omission).
    new_start = []
    for entry in adapted["start"]:
        name, *rest = entry
        if name == orig_worker:
            if worker_name not in disabled:
                new_start.append([worker_name, *rest])
            continue
        resolved = aliases.get(name, name)
        if resolved not in disabled and resolved in types:
            new_start.append([resolved, *rest])
            continue
        fallback = _find_start_fallback(
            name,
            types,
            aliases,
            disabled,
            reach_land_max,
            fallbacks,
        )
        if fallback is not None:
            new_start.append([fallback, *rest])
    adapted["start"] = new_start

    # 5. Adapt plans (army, fleet, fish) before develop so develop can prefer planned producers.
    preds = _predecessor_map(techs)
    planned_producers_by_age: dict[int, set[str]] = {a: set() for a in range(1, max_book_age + 1)}
    for plan_cfg in adapted["plans"].values():
        if not fisher_ok:
            plan_cfg["fish"] = 0
        for key, medium, reach_map in (
            ("army", "land", reach_land_by_age),
            ("fleet", "water", reach_all_by_age),
        ):
            new_rows = []
            for idx, row in enumerate(plan_cfg[key]):
                age = idx + 1
                reach = reach_map[age]
                new_row: list[str] = []
                dropped: list[str] = []
                for unit_name in row:
                    resolved = aliases.get(unit_name, unit_name)
                    if resolved not in disabled and resolved in reach and _is_mobile(resolved, types):
                        new_row.append(resolved)
                    else:
                        fb = _find_roster_fallback(
                            unit_name,
                            medium,
                            age,
                            types,
                            techs,
                            aliases,
                            disabled,
                            reach,
                            preds,
                            fallbacks,
                            allow_auto_any=False,
                        )
                        if fb is not None:
                            new_row.append(fb)
                        else:
                            dropped.append(unit_name)
                # If a previously non-empty roster became completely empty, try an auto combat fallback.
                if row and not new_row:
                    for unit_name in dropped:
                        fb = _find_roster_fallback(
                            unit_name,
                            medium,
                            age,
                            types,
                            techs,
                            aliases,
                            disabled,
                            reach,
                            preds,
                            fallbacks,
                            allow_auto_any=True,
                        )
                        if fb is not None:
                            new_row.append(fb)
                            break
                new_rows.append(new_row)
                if key == "army":
                    for unit_name in new_row:
                        for site in producers(types[unit_name], aliases):
                            if site not in disabled and site in reach_land_by_age[age]:
                                planned_producers_by_age[age].add(site)
            plan_cfg[key] = new_rows

    # 6. Adapt island crossing carrier if present.
    if isinstance(adapted.get("crossing"), dict) and adapted["crossing"].get("enabled", True):
        crossing = adapted["crossing"]
        orig_carrier = crossing.get("carrier", "transport")
        carrier = aliases.get(orig_carrier, orig_carrier)
        spec = types.get(carrier)
        carrier_valid = bool(
            spec
            and carrier not in disabled
            and carrier in reach_all_max
            and spec.medium == "water"
            and spec.transport > 0
            and spec.speed > 0
            and port_name in producers(spec, aliases)
        )
        if not carrier_valid:
            alt_carriers = [
                n
                for n in reach_all_max
                if n in types
                and types[n].medium == "water"
                and types[n].transport > 0
                and types[n].speed > 0
                and port_name in producers(types[n], aliases)
            ]
            if alt_carriers:
                carrier = min(alt_carriers, key=lambda n: (types[n].age, sum(types[n].cost), n))
                crossing["carrier"] = carrier
                if "party" in crossing and crossing["party"] > types[carrier].transport:
                    crossing["party"] = types[carrier].transport
            else:
                crossing["enabled"] = False
        elif carrier != orig_carrier:
            crossing["carrier"] = carrier

    # 7. Adapt upgrades (remove disabled, unreachable, or dead conversion techs).
    new_upgrades: list[str] = []
    seen_upgrades: set[str] = set()
    for tech_name in adapted["upgrades"]:
        resolved = aliases.get(tech_name, tech_name)
        if resolved in seen_upgrades or resolved in disabled or resolved not in reach_all_max:
            continue
        tech = techs.get(resolved)
        if tech is None:
            continue
        if (
            tech.upgrades
            and not (tech.changes or tech.effects or tech.rates or tech.supplies or tech.new_age)
            and all(after in disabled for _, after in tech.upgrades)
        ):
            continue
        seen_upgrades.add(resolved)
        new_upgrades.append(resolved)

    # 8. Adapt develop rows & append missing age-up prerequisites (land-first, distinct requires_any/bypass_any).
    guaranteed: set[str] = {base_name}
    new_develop: list[list[str]] = []
    stock = tuple(adapted.get("stock", FREE))
    age_advancing_ok = True

    for idx, row in enumerate(adapted["develop"]):
        age = idx + 1
        labor = adapted["labor"][idx]
        reach_land = reach_land_by_age[age]
        out_row: list[str] = []

        def add_building_with_prereqs(bname: str) -> None:
            if bname in guaranteed or bname in out_row or bname in disabled:
                return
            steps = _resolve_steps(
                bname,
                types,
                techs,
                aliases,
                disabled,
                frozenset(guaranteed | set(out_row)),
                age,
                allow_water=False,
                labor=labor,
                stock=stock,
                prefer=frozenset(planned_producers_by_age[age]),
            )
            if steps is None:
                return
            for step in steps:
                if step in techs:
                    if step not in seen_upgrades:
                        seen_upgrades.add(step)
                        new_upgrades.append(step)
                    guaranteed.add(step)
                elif _is_building(step, types) and step not in guaranteed and step not in out_row:
                    out_row.append(step)

        for raw_name in row:
            if raw_name == orig_house and free_housing and orig_house in disabled:
                continue
            mapped_list = depot_substitutions.get(raw_name)
            if mapped_list is None:
                mapped_list = [aliases.get(raw_name, raw_name)]
            for mapped in mapped_list:
                if mapped in disabled or mapped not in reach_land:
                    configured, cands = _fallback_list(fallbacks, "types", raw_name)
                    found = None
                    if configured:
                        for cand in cands:
                            rc = aliases.get(cand, cand)
                            if rc in reach_land and _is_building(rc, types) and types[rc].medium == "land":
                                found = rc
                                break
                    if found is None:
                        continue
                    mapped = found
                if not _is_building(mapped, types):
                    continue
                add_building_with_prereqs(mapped)

        for res_idx, resource in enumerate(RESOURCES):
            if labor[res_idx] <= 0 or resource not in new_depots:
                continue
            depot = new_depots[resource]
            if depot in reach_land and depot not in guaranteed and depot not in out_row:
                if resource not in types[base_name].accepts or resource not in book["depots"]:
                    add_building_with_prereqs(depot)

        guaranteed.update(out_row)

        # Ensure the age -> age + 1 transition is satisfiable (if any age-up tech exists).
        if age_advancing_ok and age < max_book_age and age_techs(rules, age, civ=civ):
            best_age = _best_age_plan(
                age,
                types,
                techs,
                aliases,
                disabled,
                frozenset(guaranteed),
                allow_water=False,
                labor=labor,
                stock=stock,
                prefer=frozenset(planned_producers_by_age[age]),
            )
            if best_age is None:
                # Only fall back to water-assisted age-up if no land-only path exists.
                best_age = _best_age_plan(
                    age,
                    types,
                    techs,
                    aliases,
                    disabled,
                    frozenset(guaranteed),
                    allow_water=True,
                    labor=labor,
                    stock=stock,
                    prefer=frozenset(planned_producers_by_age[age]),
                )
            if best_age is None:
                age_advancing_ok = False
            else:
                _, needed_steps = best_age
                for step in needed_steps:
                    if step in techs:
                        if step not in seen_upgrades:
                            seen_upgrades.add(step)
                            new_upgrades.append(step)
                        guaranteed.add(step)
                    elif _is_building(step, types) and step not in guaranteed and step not in out_row:
                        out_row.append(step)
                        guaranteed.add(step)

        new_develop.append(out_row)

    adapted["develop"] = new_develop
    adapted["upgrades"] = new_upgrades
    return adapted


def _detect_naval(view, types: dict[str, Spec]) -> bool:
    if any(node[4] == "water" for node in view.resources):
        return True
    for u in view.own:
        if types[u.kind].medium == "water":
            return True
        if any(item in types and types[item].medium == "water" for item in u.queue):
            return True
    for contact in (*view.visible, *view.memory):
        if contact.kind in types and types[contact.kind].medium == "water":
            return True
    return False


def _overlaps_cost(item_cost: Cost, reserve: Cost) -> bool:
    return any(need > 0 and reserved > 0 for need, reserved in zip(item_cost, reserve))


def _next_age_plan_from_profile(
    view,
    types: dict[str, Spec],
    techs: dict[str, Tech],
    aliases: dict[str, str],
    disabled: frozenset[str],
    completed_techs: frozenset[str],
    completed_buildings: frozenset[str],
    pending_buildings: frozenset[str],
    pending_techs: frozenset[str],
    allow_water: bool,
    labor,
    prefer: frozenset[str],
) -> DependencyPlan | None:
    complete = completed_techs | completed_buildings
    pending = pending_buildings | pending_techs
    planned = complete | pending

    candidates = tuple(
        tech
        for name, tech in sorted(techs.items())
        if tech.new_age == view.age + 1
        and tech.age == view.age
        and name not in disabled
        and name not in aliases
    )
    if not candidates:
        return None
    if any(t.name in completed_techs or t.name in pending_techs for t in candidates):
        return None

    best: tuple[tuple, Tech, tuple[str, ...]] | None = None
    for tech in candidates:
        steps = _resolve_steps(
            tech.name,
            types,
            techs,
            aliases,
            disabled,
            planned,
            view.age,
            allow_water,
            labor=labor,
            stock=view.stock,
            prefer=prefer,
        )
        if steps is None:
            continue
        prereq_steps = tuple(s for s in steps if s != tech.name)
        score = (
            *_score_steps(
                prereq_steps,
                types,
                techs,
                labor=labor,
                stock=view.stock,
                prefer=prefer,
            ),
            sum(tech.cost),
            round(tech.seconds, 6),
            tech.name,
        )
        if best is None or score < best[0]:
            best = (score, tech, steps)
    if best is None:
        return None
    _, tech, steps = best
    actionable = tuple(
        s
        for s in steps
        if _is_actionable_now(
            s,
            types,
            techs,
            aliases,
            disabled,
            complete,
            pending,
            completed_buildings,
            view.age,
            allow_water,
        )
    )
    total_cost, total_seconds = _step_stats(steps, types, techs)
    return DependencyPlan(tech.name, steps, actionable, total_cost, total_seconds)


def next_age_plan(
    view,
    rules: Rules,
    book: dict | None = None,
    *,
    naval: bool | None = None,
    prefer: tuple[str, ...] | set[str] | frozenset[str] = (),
) -> DependencyPlan | None:
    """Return the DependencyPlan for the next reachable age transition, or None if done/in-flight/unreachable."""
    types, techs, _, _, aliases, profile_disabled = rules.profile(view.civ, view.techs)
    disabled = profile_disabled | frozenset(view.disabled)
    completed_techs = frozenset(view.techs)
    completed_buildings = frozenset(
        u.kind for u in view.own if u.finished and _is_building(u.kind, types)
    )
    pending_buildings = frozenset(
        u.kind for u in view.own if not u.finished and _is_building(u.kind, types)
    )
    pending_techs = frozenset(
        item for u in view.own for item in u.queue if item in techs
    )
    allow_water = _detect_naval(view, types) if naval is None else bool(naval)
    labor = None
    if book and "labor" in book and book["labor"]:
        idx = max(0, min(view.age, len(book["labor"])) - 1)
        labor = book["labor"][idx]
    return _next_age_plan_from_profile(
        view,
        types,
        techs,
        aliases,
        disabled,
        completed_techs,
        completed_buildings,
        pending_buildings,
        pending_techs,
        allow_water,
        labor,
        frozenset(prefer),
    )


def _compile_plan(
    view,
    rules: Rules,
    book: dict,
    plan_cfg: dict,
    types: dict[str, Spec],
    techs: dict[str, Tech],
    supplies: dict[str, tuple[str, int]],
    aliases: dict[str, str],
    disabled: frozenset[str],
    free_housing: bool,
    age_idx: int,
    labor,
    allow_water: bool,
    completed_techs: frozenset[str],
    completed_buildings: frozenset[str],
    pending_buildings: frozenset[str],
    pending_techs: frozenset[str],
    workers_ready: bool,
    worker_trainable: bool,
    needs_house: bool,
    missing_dropoffs: frozenset[str],
) -> tuple[str | None, Cost | None, bool, bool, int, tuple[tuple[str, str], ...]]:
    """Compile the structural progression plan for a single structural state key."""
    fallbacks = book.get("fallbacks", {}) if isinstance(book.get("fallbacks"), dict) else {}
    complete = completed_techs | completed_buildings
    pending = pending_buildings | pending_techs
    planned = complete | pending

    worker_name = aliases.get(book["worker"], book["worker"])
    base_name = aliases.get(book["base"], book["base"])
    port_name = aliases.get(book["port"], book["port"])
    fisher_name = aliases.get(book["fisher"], book["fisher"])
    house_name = aliases.get(book["house"], book["house"])
    worker_target = plan_cfg["workers"][age_idx]

    # Preferred buildings from current develop, active depots and army plan break cost ties cleanly.
    prefer_buildings: set[str] = set()
    for raw_name in book["develop"][age_idx]:
        resolved = aliases.get(raw_name, raw_name)
        if resolved not in disabled and _is_building(resolved, types):
            prefer_buildings.add(resolved)
    for res_idx, resource in enumerate(RESOURCES):
        if labor[res_idx] > 0 and resource in book["depots"]:
            resolved = aliases.get(book["depots"][resource], book["depots"][resource])
            if resolved not in disabled and _is_building(resolved, types):
                prefer_buildings.add(resolved)
    for unit_name in plan_cfg["army"][age_idx]:
        resolved = aliases.get(unit_name, unit_name)
        spec = types.get(resolved)
        if spec and resolved not in disabled and spec.age <= view.age:
            for site in producers(spec, aliases):
                if site not in disabled:
                    prefer_buildings.add(site)

    age_plan = _next_age_plan_from_profile(
        view,
        types,
        techs,
        aliases,
        disabled,
        completed_techs,
        completed_buildings,
        pending_buildings,
        pending_techs,
        allow_water,
        labor,
        frozenset(prefer_buildings),
    )
    promo_name = age_plan.target if age_plan is not None else None
    promo_cost = techs[promo_name].cost if promo_name is not None else None
    promo_ready_to_save = bool(age_plan is not None and age_plan.steps == (age_plan.target,))

    candidates: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    reach_now: frozenset[str] | None = None

    def can_emit_now(name: str, *, allow_existing_building: bool = False) -> bool:
        if name in disabled or name in aliases:
            return False
        if name in techs:
            if name in complete or name in pending:
                return False
            tech = techs[name]
            if tech.age > view.age or (tech.new_age and tech.age != view.age):
                return False
            if not prerequisites(tech, complete, aliases):
                return False
            sites = producers(tech, aliases)
            return any(s in completed_buildings and s not in disabled for s in sites)
        spec = types.get(name)
        if spec is None or not spec.footprint:
            return False
        if not allow_existing_building and (name in complete or name in pending):
            return False
        if allow_existing_building and name in pending:
            return False
        if spec.age > view.age or (not allow_water and spec.medium == "water"):
            return False
        return prerequisites(spec, complete, aliases)

    def add_candidate(name: str, mode: str, *, allow_existing_building: bool = False) -> None:
        if (name, mode) in seen_pairs:
            return
        if not can_emit_now(name, allow_existing_building=allow_existing_building):
            return
        seen_pairs.add((name, mode))
        candidates.append((name, mode))

    def emit_target(target_name: str, *, mode: str) -> None:
        resolved = aliases.get(target_name, target_name)
        steps = _resolve_steps(
            resolved,
            types,
            techs,
            aliases,
            disabled,
            planned,
            view.age,
            allow_water,
            labor=labor,
            stock=view.stock,
            prefer=frozenset(prefer_buildings),
        )
        if not steps:
            return
        for step in steps:
            add_candidate(step, mode)

    # 1. Core base, urgent missing resource drop-offs (wood first), and worker production prerequisites.
    if base_name in types and base_name not in disabled and base_name not in planned:
        emit_target(base_name, mode="none")
    accepted_planned = frozenset(
        res for b in (completed_buildings | pending_buildings) for res in types[b].accepts
    )
    for resource in ("wood", "food", "gold", "stone"):
        res_idx = RESOURCES.index(resource)
        if resource in accepted_planned:
            continue
        if resource not in missing_dropoffs and labor[res_idx] <= 0:
            continue
        orig_depot = book["depots"].get(resource, "")
        depot = aliases.get(orig_depot, orig_depot) if orig_depot else ""
        if not depot or depot in disabled or depot not in types or resource not in types[depot].accepts:
            if reach_now is None:
                reach_now = _reachable_at_age(rules, view.civ, view.age, allow_water=False, base=base_name)
            depot = _find_depot_candidate(
                resource, orig_depot, types, supplies, aliases, disabled, reach_now, base_name, fallbacks
            )
        if depot and depot not in planned:
            emit_target(depot, mode="none")
    if worker_target > 0 and not workers_ready and worker_trainable:
        emit_target(worker_name, mode="none")

    # 2. Housing when approaching population limit (skip free_housing or disabled house with no replacement).
    if needs_house and not free_housing:
        cand_house = house_name
        if cand_house in disabled or cand_house not in types or types[cand_house].housing <= 0:
            if reach_now is None:
                reach_now = _reachable_at_age(rules, view.civ, view.age, allow_water=False, base=base_name)
            cand_house = _find_house_candidate(
                book["house"],
                types,
                supplies,
                aliases,
                disabled,
                reach_now,
                base_name,
                free_housing,
                fallbacks,
            )
        if (
            cand_house in types
            and cand_house not in disabled
            and types[cand_house].housing > 0
        ):
            add_candidate(cand_house, "promo", allow_existing_building=True)

    # 3. Age-up prerequisites and age-up tech itself.
    if age_plan is not None:
        for step in age_plan.actionable:
            if step == age_plan.target:
                if workers_ready:
                    add_candidate(step, "none")
            else:
                add_candidate(step, "none")

    # 4. Current-age develop buildings & active-resource depots (covers destroyed depots and stone/wood/gold).
    for raw_name in book["develop"][age_idx]:
        resolved = aliases.get(raw_name, raw_name)
        if resolved in disabled:
            continue
        if _is_building(resolved, types):
            emit_target(resolved, mode="promo")

    for res_idx, resource in enumerate(RESOURCES):
        urgent = resource in missing_dropoffs
        if labor[res_idx] <= 0 and not urgent:
            continue
        orig_depot = book["depots"].get(resource, "")
        depot = aliases.get(orig_depot, orig_depot) if orig_depot else ""
        if not depot or depot in disabled or depot not in types or resource not in types[depot].accepts:
            if not urgent and any(resource in types[b].accepts for b in (completed_buildings | pending_buildings) if b != base_name):
                continue
            if reach_now is None:
                reach_now = _reachable_at_age(rules, view.civ, view.age, allow_water=False, base=base_name)
            depot = _find_depot_candidate(
                resource,
                orig_depot,
                types,
                supplies,
                aliases,
                disabled,
                reach_now,
                base_name,
                fallbacks,
            )
        if depot and depot not in planned:
            emit_target(depot, mode="none" if urgent else "promo")

    # 5. Naval transition (port, fisher, fleet units, optional island transport).
    if allow_water:
        fleet_row = plan_cfg["fleet"][age_idx]
        crossing = book.get("crossing", {})
        crossing_active = (
            isinstance(crossing, dict)
            and crossing.get("enabled", False)
            and view.age >= crossing.get("min_age", 2)
        )
        if (plan_cfg["fish"] > 0 or fleet_row or crossing_active) and port_name not in disabled:
            emit_target(port_name, mode="promo")
        if plan_cfg["fish"] > 0 and fisher_name not in disabled:
            emit_target(fisher_name, mode="promo")
        for ship_name in fleet_row:
            resolved = aliases.get(ship_name, ship_name)
            if resolved not in disabled and resolved in types:
                emit_target(resolved, mode="promo")
        if crossing_active:
            carrier = aliases.get(crossing.get("carrier", "transport"), crossing.get("carrier", "transport"))
            if carrier not in disabled and carrier in types:
                emit_target(carrier, mode="promo")

    # 6. Current-age military roster producers and required unit techs (including optional requires_any).
    for unit_name in plan_cfg["army"][age_idx]:
        resolved = aliases.get(unit_name, unit_name)
        if resolved not in disabled and resolved in types:
            emit_target(resolved, mode="promo")

    # 7. Optional upgrades from book["upgrades"] (defer when saving for an upcoming age transition).
    active_roster = {
        aliases.get(n, n)
        for n in (*plan_cfg["army"][age_idx], *(plan_cfg["fleet"][age_idx] if allow_water else ()))
    }
    for raw_tech in book["upgrades"]:
        resolved = aliases.get(raw_tech, raw_tech)
        tech = techs.get(resolved)
        if tech is None or resolved in disabled or resolved in planned:
            continue
        if tech.upgrades and not any(after in active_roster for _, after in tech.upgrades):
            continue
        add_candidate(resolved, "optional")

    return promo_name, promo_cost, promo_ready_to_save, workers_ready, view.age, tuple(candidates)


def _filter_actions(
    compiled: tuple[str | None, Cost | None, bool, bool, int, tuple[tuple[str, str], ...]],
    types: dict[str, Spec],
    techs: dict[str, Tech],
    stock: Cost,
) -> tuple[str, ...]:
    promo_name, promo_cost, _, workers_ready, age, candidates = compiled
    promo_reserve = promo_cost if (promo_cost is not None and workers_ready) else None
    surplus = (
        [max(0, have - need) for have, need in zip(stock, promo_reserve)]
        if promo_reserve is not None
        else None
    )
    optional_surplus = (
        surplus
        if surplus is not None
        else (
            [max(0, have - need) for have, need in zip(stock, promo_cost)]
            if promo_cost is not None
            else None
        )
    )
    actions: list[str] = []
    emitted: set[str] = set()
    for name, mode in candidates:
        if name in emitted:
            continue
        obj = _item(name, types, techs)
        if obj is None:
            continue
        if mode == "promo" and promo_reserve is not None and surplus is not None:
            if _overlaps_cost(obj.cost, promo_reserve):
                if any(need > rem for need, rem in zip(obj.cost, surplus)):
                    continue
                for i, need in enumerate(obj.cost):
                    surplus[i] = max(0, surplus[i] - need)
        elif mode == "optional" and promo_name is not None and promo_cost is not None and (age < 3 or workers_ready):
            if _overlaps_cost(obj.cost, promo_cost) and optional_surplus is not None:
                if any(need > have for need, have in zip(obj.cost, optional_surplus)):
                    continue
                for i, need in enumerate(obj.cost):
                    optional_surplus[i] = max(0, optional_surplus[i] - need)
        emitted.add(name)
        actions.append(name)
    return tuple(actions)


def plan_step(
    view,
    rules: Rules,
    book: dict,
    plan: str | None = None,
    *,
    naval: bool | None = None,
    profile=None,
    cache=None,
) -> tuple[tuple[str, ...], str | None, bool, tuple]:
    """Compute (actions, age_target, age_ready_to_save, next_cache) using controller-local caching.

    `cache` is an opaque immutable tuple owned by the caller's controller (never global state),
    safe under deepcopy and deterministic replay.
    """
    plan_name = book["default"] if plan is None else plan
    if plan_name not in book["plans"]:
        raise ValueError(f"unknown strategy {plan_name!r}")
    plan_cfg = book["plans"][plan_name]

    types, techs, _, supplies, aliases, profile_disabled = (
        profile if profile is not None else rules.profile(view.civ, view.techs)
    )
    disabled = profile_disabled | frozenset(view.disabled)
    faction = rules.civilizations.get(view.civ) if view.civ else None
    free_housing = bool(faction and faction.free_housing)

    age_idx = max(0, min(view.age, len(book["labor"]), len(book["develop"])) - 1)
    labor = book["labor"][age_idx]
    allow_water = _detect_naval(view, types) if naval is None else bool(naval)

    completed_techs = frozenset(view.techs)
    completed_buildings = frozenset(
        u.kind for u in view.own if u.finished and _is_building(u.kind, types)
    )
    pending_buildings = frozenset(
        u.kind for u in view.own if not u.finished and _is_building(u.kind, types)
    )
    pending_techs = frozenset(
        item for u in view.own for item in u.queue if item in techs
    )

    worker_name = aliases.get(book["worker"], book["worker"])
    worker_count = sum(1 for u in view.own if u.kind == worker_name) + sum(
        1 for u in view.own for item in u.queue if item == worker_name
    )
    worker_target = plan_cfg["workers"][age_idx]
    worker_trainable = (
        worker_name in types
        and worker_name not in disabled
        and worker_name not in aliases
        and types[worker_name].age <= view.age
    )
    workers_ready = worker_count >= worker_target or not worker_trainable

    if not free_housing:
        pending_pop = sum(
            types[item].pop for u in view.own for item in u.queue if item in types
        )
        pending_housing = sum(
            types[u.kind].housing for u in view.own if not u.finished and u.kind in types
        )
        used = view.pop + pending_pop
        cap = view.pop_cap or 0
        projected_limit = view.limit + pending_housing
        if cap:
            projected_limit = min(cap, projected_limit)
            needs_house = projected_limit < cap and projected_limit - used <= max(1, view.age)
        else:
            needs_house = projected_limit <= used
        needs_house = bool(needs_house and (worker_count < worker_target or plan_cfg["force"][age_idx] > 0))
    else:
        needs_house = False

    accepted_now = frozenset(res for b in completed_buildings for res in types[b].accepts)
    missing_dropoffs_set: set[str] = set()
    if len(accepted_now) < len(RESOURCES):
        known_res: dict[int, str] | None = None
        for u in view.own:
            if u.cargo and u.cargo_kind and u.cargo_kind not in accepted_now:
                missing_dropoffs_set.add(u.cargo_kind)
            elif u.order.verb == "gather" and u.order.target:
                if known_res is None:
                    known_res = {row[0]: row[1] for row in view.resources if row[4] == "land"}
                kind = known_res.get(u.order.target)
                if kind and kind not in accepted_now:
                    missing_dropoffs_set.add(kind)
    missing_dropoffs = frozenset(missing_dropoffs_set)

    unfunded_stock = tuple(
        view.stock[i] if labor[i] <= 0 else -1 for i in range(len(RESOURCES))
    )
    key = (
        plan_name,
        view.civ,
        view.age,
        view.techs,
        view.disabled,
        completed_buildings,
        pending_buildings,
        pending_techs,
        workers_ready,
        needs_house,
        missing_dropoffs,
        allow_water,
        unfunded_stock,
    )
    if cache is not None and cache[0] == key:
        compiled = cache[1]
    else:
        compiled = _compile_plan(
            view,
            rules,
            book,
            plan_cfg,
            types,
            techs,
            supplies,
            aliases,
            disabled,
            free_housing,
            age_idx,
            labor,
            allow_water,
            completed_techs,
            completed_buildings,
            pending_buildings,
            pending_techs,
            workers_ready,
            worker_trainable,
            needs_house,
            missing_dropoffs,
        )
        cache = (key, compiled)

    actions = _filter_actions(compiled, types, techs, view.stock)
    return actions, compiled[0], compiled[2], cache


def next_actions(
    view,
    rules: Rules,
    book: dict,
    plan: str | None = None,
    *,
    naval: bool | None = None,
) -> tuple[str, ...]:
    """Return deterministic tuple of currently buildable buildings or researchable techs to add next.

    Reads only the seat's public `view`, `rules`, `book` and strategy `plan` name.
    Distinguishes completed vs in-flight items, repairs missing/destroyed prerequisites,
    supports naval transition when water is observed, and avoids prematurely consuming
    resources needed for an upcoming age transition.
    """
    actions, _, _, _ = plan_step(view, rules, book, plan, naval=naval)
    return actions
