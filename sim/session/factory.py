"""Declarative game constructors. Extra mode names only resolve through host-owned callables."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from math import ceil, pi, sin, sqrt
from pathlib import Path
from typing import Protocol

from .. import arena, match, scenario, Rules, World
from ..rules import integer, number
from .codec import decode, encode, keys, read, require
from .orders import copy_policy, seat_list


class Factory(Protocol):
    def __call__(self, config: dict, *, seed: int, rules: Rules, reverse: bool) -> tuple[World, dict]:
        """Create a fresh trace-enabled world and optional native seat controllers."""
        ...


def _arena(data):
    params = dict(data)
    for key in ("left", "right"):
        roster = params[key]
        if not isinstance(roster, arena.Army):
            params[key] = (arena.Army(**roster) if isinstance(roster, dict) and "roster" in roster
                           else arena.Army(roster))
    return arena.Arena(**params)


def specification(mode, config, seed, reverse, interval, rules, book, limits):
    """Only explicit Python/CLI inputs may name files. Everything persisted is inline."""
    if isinstance(config, (str, Path)):
        config = read(config, limits)
    require(isinstance(config, (match.Match, arena.Arena, dict)), "expected a game definition")
    require(mode == "match" or book is None, "opening books only apply to matches")
    if mode == "match":
        game = config if isinstance(config, match.Match) else match.Match(**config)
        book = read(book, limits) if isinstance(book, (str, Path)) else book
        require(book is None or isinstance(book, dict), "invalid opening book")
        book = match.openings(book)
        config = asdict(game)
    elif mode == "arena":
        config = arena.settings(config if isinstance(config, arena.Arena) else _arena(config))
    if isinstance(rules, (str, Path)):
        rules = read(rules, limits)
    if rules is None:
        rules = Rules.load()
    if isinstance(rules, dict):
        rules = Rules.from_dict(rules)
    require(isinstance(rules, Rules), "invalid rules")
    require(isinstance(config, dict), "mode and configuration disagree")
    spec = dict(mode=mode, config=config,
                seed=config.get("seed", 0) if seed is None else seed, reverse=reverse,
                interval=config.get("interval", 1) if interval is None else interval,
                rules=rules.export(), book=book)
    return decode(encode(spec), limits)


def _amplified(value, key, modifiers):
    # A mod's JSON order need not match research order. Count all positive
    # additions before multiplication and allow for per-effect integer rounding.
    factors = []
    for effect in modifiers:
        factor = max(1, dict(effect.multiply).get(key, 1))
        gain = max(0, dict(effect.add).get(key, 0))
        value += ceil(gain)
        if factor > 1:
            if factor % 1:
                value += 1
            factors.append(factor)
    for factor in factors:
        value *= factor
    return ceil(value)


def _budget_rules(rules, limits):
    # Bound repeated sight-bin and projectile allocation before constructing any world.
    # Multiple civilizations are alternatives, never cumulative effects on one seat.
    def upper(key):
        bound = max(getattr(u, key) for u in rules.types.values())
        for_civ = (_amplified(bound, key, v.effects) for v in rules.civilizations.values())
        bound = max(for_civ, default=bound)
        bound += sum(v for tech in rules.techs.values() for k, v in tech.changes if k == key)
        return _amplified(bound, key, (e for t in rules.techs.values() for e in t.effects))

    shots = upper("shots")
    require(upper("sight") <= limits.radius, "rule sight exceeds budget")
    require(shots + max(upper("garrison"), upper("transport")) // 2 <= limits.shots,
            "shot count exceeds budget")
    for item in rules.types.values():
        require(item.footprint**2 <= limits.cells, "rule geometry exceeds budget")
    return shots


def _kind_shots(rules, kind, fallback):
    spec = rules.types.get(kind)
    if spec is None:
        return fallback
    # Named targets take precedence over group names, just as in civilizations.affected.
    tags = {kind, f"group:{spec.group}"}
    if spec.group not in rules.types and spec.group not in rules.techs:
        tags.add(spec.group)
    # Tech.changes does not admit shots. Only declarative effects can amplify it.
    shared = [e for t in rules.techs.values() for e in t.effects if tags.intersection(e.targets)]
    upper = _amplified(spec.shots, "shots", shared)
    for civ in rules.civilizations.values():
        effects = list(shared)
        effects.extend(e for e in civ.effects if tags.intersection(e.targets))
        for _, triggered in civ.on_research:
            effects.extend(e for e in triggered if tags.intersection(e.targets))
        upper = max(upper, _amplified(spec.shots, "shots", effects))
    return upper


def _check_volley(volley, rules, fallback, limits):
    for kind, (base, _, max_extra, _, _) in volley.weapons.items():
        shots = (_kind_shots(rules, kind, fallback) if base is None else base) + max_extra
        require(shots <= limits.shots, "volley shot count exceeds budget")


def _budget_volley(systems, rules, fallback, limits):
    if not isinstance(systems, dict) or "volley" not in systems:
        return
    raw = systems["volley"]
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("systems['volley'] must be a JSON object or null")
    from ..volley import Volleys
    _check_volley(Volleys({} if raw is None else raw), rules, fallback, limits)


def _check_bursts(bursts, limits):
    for weapon in bursts.weapons.values():
        require(weapon.total <= limits.shots, "burst shot count exceeds budget")


def _budget_bursts(systems, limits):
    if isinstance(systems, dict) and isinstance(systems.get("bursts"), dict):
        rows = systems["bursts"].get("weapons")
        for row in rows.values() if isinstance(rows, dict) else ():
            # A stream is expanded while parsing. Refuse an absurd count before that.
            stream = row.get("stream") if isinstance(row, dict) else None
            count = stream.get("count") if isinstance(stream, dict) else None
            require(type(count) is not int or count <= limits.shots, "burst shot count exceeds budget")
        from ..bursts import Bursts
        _check_bursts(Bursts(systems["bursts"]), limits)


def _budget_arena(cfg, limits):
    counts = [sum(count for _, count in group.roster) for group in (cfg.left, cfg.right)]
    require(sum(counts) + 2 <= limits.entities, "arena exceeds entity budget")
    n = max(counts)
    files = ceil(sqrt(2 * n))
    margin = max(9, ceil(n / files) * 2 + 3)
    limits.grid(2 * ceil(cfg.distance / 2 + margin), 2 * max(9, files + 3, cfg.gap))


def _budget_match(cfg, book, limits):
    n = len(cfg.teams)
    count = n * (2 + len(book["start"]) + len(book["sites"]))
    require(count <= limits.entities, "opening exceeds entity budget")
    raw = book.get("landscape")
    if raw is not None:
        from ..landscape import _parse_config
        terrain = _parse_config(raw, n)
        if terrain.enabled:
            f, m, h, r = terrain.forests, terrain.minerals, terrain.hills, terrain.river
            count += f.groves * f.max_size + (m.gold + m.stone) * m.cluster_size
            require(count <= limits.entities, "landscape exceeds entity budget")
            require(h.count + h.cliffs <= limits.cells, "landscape exceeds map budget")
            if h.count:
                require(h.radius <= limits.radius, "hill radius exceeds budget")
            if r.enabled:
                require(r.meander <= limits.radius and r.ford_width <= limits.cells,
                        "river exceeds budget")
            if raw:
                require(terrain.safe_radius <= limits.radius, "safe radius exceeds budget")
    if cfg.terrain == "islands":
        islands = book.get("islands", {})
        half, edge = islands.get("half_width", 11), islands.get("edge_water", 5)
        limits.grid(2 * (integer(half) + integer(edge)) + (n-1) * cfg.spacing,
                    integer(islands.get("depth", 18)) + integer(islands.get("north_water", 2))
                    + integer(islands.get("south_water", 16)))
    elif cfg.terrain == "coast":
        limits.grid(32 + (n-1) * cfg.spacing, 36)
    elif cfg.terrain == "open":
        size = 2 * (ceil(cfg.spacing / (2 * sin(pi / n))) + 16)
        limits.grid(size, size)
    raw_wild = book.get("wildlife")
    if isinstance(raw_wild, dict) and isinstance(raw_wild.get("groups"), list):
        wild_count = 0
        for row in raw_wild["groups"]:
            if not isinstance(row, dict):
                continue
            g_cnt = row.get("count", 1)
            g_rep = row.get("repeats", 1)
            max_cnt = g_cnt if type(g_cnt) is int and g_cnt > 0 else 1
            max_rep = g_rep if type(g_rep) is int and g_rep > 0 else 1
            scale = row.get("scale")
            if isinstance(scale, dict):
                vals = []
                if isinstance(scale.get("by_seats"), dict):
                    vals = [v for v in scale["by_seats"].values() if type(v) is int and v > 0]
                elif isinstance(scale.get("by_area"), list):
                    vals = [b["value"] for b in scale["by_area"]
                            if isinstance(b, dict) and type(b.get("value")) is int and b["value"] > 0]
                if vals:
                    if scale.get("target") == "count":
                        max_cnt = max(max_cnt, max(vals))
                    elif scale.get("target") == "repeats":
                        max_rep = max(max_rep, max(vals))
            wild_count += n * max_cnt * max_rep
        count += wild_count
        require(count <= limits.entities, "wildlife exceeds entity budget")
    economy = book.get("economy", {})
    require(isinstance(economy, dict), "expected economy settings")
    require(integer(economy.get("siege_site_extra", 0)) <= limits.radius,
            "search radius exceeds budget")
    if "site_fallback" in economy:
        fallback = economy["site_fallback"]
        require(isinstance(fallback, dict), "invalid site fallback")
        require(integer(fallback.get("extra"), 1) <= limits.radius,
                "search radius exceeds budget")


def _budget_scenario(cfg, limits):
    require(sum(len(cfg.get(k, [])) for k in ("slots", "units", "nodes")) <= limits.entities,
            "scenario exceeds entity budget")
    require(len(cfg.get("orders", [])) <= limits.orders, "too many initial orders")
    layout = cfg["map"]
    if isinstance(layout, dict) and "rows" in layout:
        layout = layout["rows"]
        require(isinstance(layout, list), "expected rows as a list")
    if isinstance(layout, list):
        limits.grid(len(layout[0]) if layout else 0, len(layout))
    else:
        limits.grid(layout["width"], layout["height"])


def construct(spec, factories, limits):
    keys(spec, "mode", "config", "seed", "reverse", "rules", "book", "interval")
    mode, cfg, book = spec["mode"], deepcopy(spec["config"]), deepcopy(spec["book"])
    require(type(mode) is str and mode and type(cfg) is dict, "expected inline game settings")
    require(type(spec["reverse"]) is bool, "reverse must be boolean")
    require(type(book) is dict if mode == "match" else book is None, "invalid embedded openings")
    require(type(spec["rules"]) is dict, "expected inline rules")
    rules = Rules.from_dict(deepcopy(spec["rules"]))
    max_shots = _budget_rules(rules, limits)
    options = dict(seed=integer(spec["seed"]), rules=rules)
    reverse = spec["reverse"]
    if mode == "match":
        game = match.Match(**cfg)
        _budget_match(game, book, limits)
        _budget_volley(book.get("systems"), rules, max_shots, limits)
        _budget_bursts(book.get("systems"), limits)
        w, native = match.setup(game, **options, book=book, reverse=reverse, trace=True)
    elif mode == "arena":
        game = _arena(cfg)
        _budget_arena(game, limits)
        _budget_volley(game.systems, rules, max_shots, limits)
        _budget_bursts(game.systems, limits)
        w, native = arena.setup(game, **options, reverse=reverse, trace=True)
    elif mode == "scenario":
        require(not reverse, "reflect hand-authored scenarios explicitly")
        _budget_scenario(cfg, limits)
        _budget_volley(cfg.get("systems"), rules, max_shots, limits)
        _budget_bursts(cfg.get("systems"), limits)
        w, native = scenario.reset(cfg, **options, trace=True), {}
    else:
        factory = (factories or {}).get(mode)
        require(callable(factory), f"unknown game factory: {mode}")
        w, native = factory(cfg, **options, reverse=reverse)
        native = {seat: copy_policy(policy) for seat, policy in native.items()}
    require(isinstance(w, World) and w.trace and w.tick == 0 and w.outcome is None,
            "factory must return a fresh trace-enabled world")
    require(w.rules.fingerprint == rules.fingerprint and w.seed == options["seed"],
            "factory did not honor the embedded rules or seed")
    if w.systems is not None and w.systems.volley is not None:
        _check_volley(w.systems.volley, rules, max_shots, limits)
    if w.systems is not None and w.systems.bursts is not None:
        _check_bursts(w.systems.bursts, limits)
    limits.grid(w.grid.width, w.grid.height)
    predators = len(w.systems.wildlife.predators) if (w.systems is not None and w.systems.wildlife is not None) else 0
    require(len(w.units) + len(w.nodes) + len(w.players) + predators <= limits.entities, "too many entities")
    seat_list(native, w.players)
    seconds = number(spec["interval"], .000001)
    interval = w.ticks(seconds)
    require(interval >= 1 and abs(interval / w.hz - seconds) <= 1e-8,
            "decision interval must align with ticks")
    return w, native, interval
