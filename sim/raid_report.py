"""Read-only referee-side post-match raid and building-fire breakdown.

Analyzes World state and referee event traces (with optional explicit external
sampling) to decompose:
  - defensive building fire damage and direct vs multi-source kills,
  - enemy target damage across villagers, military production buildings,
    worker production buildings, and non-production/non-military buildings,
  - ram and siege building damage separated from command history (never
    equating zero damage with no orders),
  - explicit unknown boundaries when trace or external samples are missing.

Never mutates World, never refreshes visibility, and never exposes referee
information to in-game player views or controllers. Depends only on Python
3.11+ stdlib and core ``sim`` modules.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict
import hashlib
import json
from math import isfinite
import weakref

from . import combat
from .cadence import PERSISTENT_VERBS
from .rules import integer, producers
from .world import World

SCHEMA = "sim.raid_report.v1"
SAMPLE_SCHEMA = "sim.raid_sample.v1"

TARGET_CATEGORIES = (
    "villager",
    "water_worker",
    "military_unit",
    "other_unit",
    "military_production_building",
    "worker_production_building",
    "other_production_building",
    "non_production_building",
)
BUILDING_CATEGORIES = frozenset((
    "military_production_building",
    "worker_production_building",
    "other_production_building",
    "non_production_building",
))
NON_MILITARY_BUILDING_CATEGORIES = frozenset((
    "other_production_building",
    "non_production_building",
))
WORKER_CATEGORIES = frozenset(("villager", "water_worker"))

_EXPOSURE_REASON = (
    "World.events does not log per-tick unit positions, autonomous assault/guard "
    "pursuit targets, or time spent inside enemy building range; attach explicit "
    "external sampling (e.g. RaidSampler) to measure exposure without extrapolating "
    "from final-state distances"
)
_RAM_IDLE_REASON = (
    "World.events does not log silent transitions to idle (such as target loss or "
    "arrival outside orders) or per-tick blocked duration; attach explicit external "
    "sampling (e.g. RaidSampler) to observe per-sample idle/blocked state"
)
_PARTIAL_TRACE_REASON = (
    "event trace is disabled, truncated, or inconsistent with world.counts; "
    "trace-dependent metrics are reported as null rather than defaulted to 0"
)


def _num(value: int | float) -> int | float:
    if type(value) is int:
        return value
    val = float(value)
    if not isfinite(val):
        raise ValueError(f"non-finite numeric value: {value!r}")
    rounded = round(val, 6)
    if rounded == 0:
        return 0
    return int(rounded) if rounded.is_integer() else rounded


def _ratio(part: float, total: float) -> float | None:
    if total <= 0:
        return None
    return _num(round(part / total, 6))


def _side_key(slot) -> str:
    return f"team:{slot.team}" if slot.team is not None else f"solo:{slot.id}"


def _spec(world: World, owner: int | None, kind: str | None):
    if not kind:
        return None
    if owner in world.players and kind in world.players[owner].types:
        return world.players[owner].types[kind]
    return world.rules.types.get(kind)


def _ram_identity(world, catalog=None):
    """Return identified rams and unresolved siege names, using no hidden state."""
    if catalog is not None:
        if world.rules.fingerprint != catalog.rules.fingerprint:
            raise ValueError("ram catalog and world rules differ")
        known = {k for k, code in catalog.ids.items() if catalog.objects.get(code) == k}
        roots = {k for k in known if catalog.is_ram(catalog.ids[k])}
    else:
        roots = {"ram", "feudal_battering_ram", "battering_ram", "capped_ram", "siege_ram"}
        known = roots | {"mangonel", "onager", "siege_onager", "scorpion", "heavy_scorpion",
                         "bombard_cannon", "trebuchet", "siege_tower"}
    kinds = roots.intersection(world.rules.types)
    for p in world.players.values():
        kinds.update(p.aliases[k] for k in roots if k in p.aliases)
    changed = True
    while changed:
        changed = False
        for tech in world.rules.techs.values():
            for src, dst in tech.upgrades:
                if src in kinds and dst not in kinds:
                    kinds.add(dst)
                    changed = True
    unresolved = {n for n, spec in world.rules.types.items()
                  if spec.group == "siege" and n not in kinds and n not in known}
    return frozenset(kinds), unresolved


def _ram_policy(catalog):
    # A null index fingerprint alone cannot distinguish the fallback object table
    # from canonical-name recognition, nor either from older sampler versions.
    mode = "canonical_names" if catalog is None else (
        "builtin_catalog" if catalog.digest is None else "indexed_catalog")
    return {"version": 1, "mode": mode, "index": catalog.digest if catalog is not None else None}


def _unknown_ram_section(section, kinds):
    # Don't publish a numeric zero for an aggregate that might include an
    # unresolved actor. The independent all-siege report remains available.
    return {**dict.fromkeys(section), "trace_available": section["trace_available"],
            "identity_status": "unknown", "unresolved_kinds": sorted(kinds),
            "end_snapshot": dict.fromkeys(section["end_snapshot"])}



def _initial_techs(world: World, slot) -> list[str]:
    """Mirror ``World.__init__``: age techs with effects or civ ``on_research`` triggers, then slot techs.

    ``_replay_trace`` compares the replayed list with ``Player.techs`` and reports
    ``techs_mismatch`` if this ever drifts from the real starting state.
    """
    faction = world.rules.civilizations.get(slot.civ)
    triggers = dict(faction.on_research) if faction else {}
    initial = sorted(
        (t for t in world.rules.techs.values() if 0 < t.new_age <= slot.age),
        key=lambda t: (t.new_age, t.name),
    )
    techs = [
        t.name
        for t in initial
        if t.upgrades or t.changes or t.effects or t.rates or t.supplies or t.name in triggers
    ]
    techs.extend(slot.techs)
    return techs


def _new_dmg() -> dict[str, int | float]:
    return {"hits": 0, "actual": 0.0, "overkill": 0.0}


def _add_dmg(bucket: dict, actual: float, overkill: float) -> None:
    bucket["hits"] += 1
    bucket["actual"] += actual
    bucket["overkill"] += overkill


def _merge_dmg(dst: dict, src: dict) -> None:
    dst["hits"] += src["hits"]
    dst["actual"] += src["actual"]
    dst["overkill"] += src["overkill"]


def _merge_dmg_map(dst: dict, src: dict) -> None:
    for k, v in src.items():
        _merge_dmg(dst[k], v)


def _fin_dmg(bucket: dict) -> dict[str, int | float]:
    return {
        "hits": int(bucket["hits"]),
        "actual": _num(bucket["actual"]),
        "overkill": _num(bucket["overkill"]),
        "raw": _num(bucket["actual"] + bucket["overkill"]),
    }


def _fin_dmg_map(buckets: dict) -> dict[str, dict]:
    return {k: _fin_dmg(v) for k, v in sorted(buckets.items())}


def _unit_category(spec) -> str:
    if spec.gathers or spec.group == "worker":
        return "villager" if spec.medium == "land" else "water_worker"
    if spec.group in ("merchant", "support") or spec.attack <= 0:
        return "other_unit"
    return "military_unit"


def _build_classifier(world: World):
    """Build rules-driven per-seat and global entity category classifiers."""
    def _classify_catalog(types_map, aliases=None, disabled=frozenset()):
        aliases = aliases or {}
        produced_roles: dict[str, set[str]] = defaultdict(set)
        for name, spec in types_map.items():
            if spec.footprint or name in disabled:
                continue
            role = _unit_category(spec)
            for prod in producers(spec, aliases):
                produced_roles[prod].add(role)
        roles: dict[str, str] = {}
        for name, spec in types_map.items():
            if not spec.footprint:
                roles[name] = _unit_category(spec)
            else:
                trained = produced_roles.get(name, set())
                if "military_unit" in trained:
                    roles[name] = "military_production_building"
                elif trained & WORKER_CATEGORIES:
                    roles[name] = "worker_production_building"
                elif "other_unit" in trained:
                    roles[name] = "other_production_building"
                else:
                    roles[name] = "non_production_building"
        return roles

    global_roles = _classify_catalog(world.rules.types)
    seat_roles = {
        pid: _classify_catalog(p.types, p.aliases, p.disabled)
        for pid, p in world.players.items()
    }

    def classify(owner: int | None, kind: str | None) -> str:
        if not kind:
            return "unknown"
        if owner in seat_roles and kind in seat_roles[owner]:
            return seat_roles[owner][kind]
        return global_roles.get(kind, "unknown")

    return classify, global_roles, seat_roles


def _check_trace(world: World) -> dict:
    expected_counts = {k: v for k, v in world.counts.items() if v}
    recorded_counts = Counter(e.get("event") for e in world.events if isinstance(e, dict))
    expected_total = sum(expected_counts.values())
    recorded_total = len(world.events)
    diffs = {
        k: expected_counts.get(k, 0) - recorded_counts.get(k, 0)
        for k in sorted(expected_counts.keys() | recorded_counts.keys())
        if expected_counts.get(k, 0) != recorded_counts.get(k, 0)
    }
    if not world.trace:
        status, complete = "disabled", False
    elif recorded_total < expected_total:
        status, complete = "truncated", False
    elif diffs or recorded_total != expected_total:
        status, complete = "mismatch", False
    else:
        status, complete = "complete", True
    return {
        "enabled": bool(world.trace),
        "complete": complete,
        "status": status,
        "recorded_events": recorded_total,
        "expected_events": expected_total,
        "missing_events": diffs,
    }


def _damage_entries(event: dict):
    """Unpack standard single-target damage events or multi-hit splash payloads."""
    for key in ("hits", "targets"):
        seq = event.get(key)
        if isinstance(seq, list):
            for idx, item in enumerate(seq):
                if isinstance(item, dict):
                    yield (
                        item.get("target"),
                        item.get("damage", 0),
                        item.get("overkill", 0),
                        item.get("hp"),
                        item.get("splash", event.get("splash")),
                        idx > 0,
                    )
            return
    yield (
        event.get("target"),
        event.get("damage", 0),
        event.get("overkill", 0),
        event.get("hp"),
        event.get("splash"),
        False,
    )


_BINDING_REASON = (
    "samples could not be matched to this world's full history: the event log is "
    "missing or incomplete, the samples end before world.tick, or the rows carry no "
    "binding; sampled metrics are reported but their provenance stays unknown"
)


def _digest(data) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=repr)
    return hashlib.sha256(raw.encode()).hexdigest()


def _config_digest(world: World) -> str:
    """Inputs that never change during a match: clock, seed, limits, rules, seats, map, modules."""
    return _digest({
        "hz": world.hz,
        "seed": world.seed,
        "limit": world.limit,
        "victory": world.victory,
        "rules": world.rules.fingerprint,
        "systems": world.systems.settings if world.systems is not None else None,
        "slots": [asdict(p.slot) for _, p in sorted(world.players.items())],
        "rows": world.grid.rows,
        "heights": world.grid.heights,
    })


def _counter_rows(counter) -> list:
    return sorted(([list(k) if isinstance(k, tuple) else k, n] for k, n in counter.items() if n), key=repr)


def _end_digest(world: World) -> str:
    """Read-only state at the current tick (no ``_refresh``); taken once per export, never per tick."""
    return _digest({
        "tick": world.tick,
        "outcome": world.outcome,
        "units": [asdict(u) for u in sorted(world.units.values(), key=lambda unit: unit.id)],
        "nodes": [asdict(n) for n in sorted(world.nodes.values(), key=lambda node: node.id)],
        "players": [
            [pid, bool(p.defeated), p.age, p.next_id, p.pop, p.housing, p.reserved, list(p.stock), list(p.techs)]
            for pid, p in sorted(world.players.items())
        ],
        "counts": _counter_rows(world.counts),
        "losses": _counter_rows(world.losses),
        "produced": _counter_rows(world.produced),
        "constructed": _counter_rows(world.constructed),
    })


def _feed_event(hasher, event) -> None:
    raw = json.dumps(event, sort_keys=True, separators=(",", ":"), default=repr).encode()
    hasher.update(len(raw).to_bytes(8, "big"))
    hasher.update(raw)


class RaidSampler:
    """Explicit read-only external sampler for exposure, pursuit, and ram activity.

    Compatible with ``sim.run.run(world, bots, sample=sampler)`` or manual calls
    ``sampler(world)`` on strictly increasing ticks. Never mutates ``world``
    and never refreshes player visibility.

    The first call binds the sampler to that ``World`` object (weak reference);
    sampling any other world raises until ``reset()``. Each tick only hashes the
    events appended since the previous call; ``export()`` adds a static config
    digest, the event-log digest and one end-state digest so ``summarize`` can
    reject samples taken from a world with another layout, orders, rules or end.
    """

    def __init__(self, *, catalog=None) -> None:
        self.catalog = catalog
        self.reset()

    def reset(self) -> None:
        self._hz: int | None = None
        self._seed: int | None = None
        self._seats: tuple[int, ...] | None = None
        self._world = None
        self._ram_policy = None
        self._config: str | None = None
        self._events = hashlib.sha256()
        self._cursor = 0
        self._last_event = None
        self._history_ok = False
        self._samples: list[dict] = []

    @property
    def samples(self) -> tuple[dict, ...]:
        return tuple(self._samples)

    def __call__(self, world: World) -> None:
        if not isinstance(world, World):
            raise TypeError(f"expected a World instance, got {type(world).__name__}")
        first = self._world is None
        if not first:
            if self._world() is not world:
                raise ValueError("RaidSampler cannot mix samples from different worlds; call reset() first")
            if self._samples and world.tick <= self._samples[-1]["tick"]:
                raise ValueError(
                    f"RaidSampler requires strictly increasing ticks; "
                    f"got {world.tick} after {self._samples[-1]['tick']}"
                )

        policy = _ram_policy(self.catalog)
        if not first and policy != self._ram_policy:
            raise ValueError("RaidSampler cannot change ram classification while sampling")
        ram_kinds, _ = _ram_identity(world, self.catalog)
        armed_buildings = []
        for u in world.units.values():
            if u.inside or u.builders_needed or u.owner not in world.players or world.players[u.owner].defeated:
                continue
            spec = _spec(world, u.owner, u.kind)
            if spec is not None and spec.footprint and combat.armed(u, spec):
                armed_buildings.append((u, spec))

        exposures: list[dict] = []
        rams: list[dict] = []
        siege: list[dict] = []

        for u in sorted(world.units.values(), key=lambda unit: unit.id):
            if u.owner not in world.players:
                continue
            uspec = _spec(world, u.owner, u.kind)
            if uspec is None or uspec.footprint:
                continue

            entry = {
                "id": u.id,
                "owner": u.owner,
                "kind": u.kind,
                "order_verb": u.order.verb,
                "blocked": bool(u.blocked > 0),
                "inside": bool(u.inside),
            }
            if u.kind in ram_kinds:
                rams.append(entry)
            if uspec.group == "siege":
                siege.append(dict(entry))

            if u.inside:
                continue

            threats: set[str] = set()
            threat_owners: set[int] = set()
            for b, bspec in armed_buildings:
                if world.allied(b.owner, u.owner):
                    continue
                if combat.can_fire(b, u, bspec, uspec):
                    threats.add(b.kind)
                    threat_owners.add(b.owner)

            if threats:
                pursuing_worker = False
                # Check active attack order target (including recently garrisoned or
                # remembered targets the unit is still walking toward) and current focus.
                candidates: list[tuple[int, bool]] = []
                if u.order.verb == "attack" and u.order.target:
                    candidates.append((u.order.target, True))
                if u.focus and u.focus != u.order.target:
                    candidates.append((u.focus, False))
                mem = world.players[u.owner].memory
                for tid, allow_vanished in candidates:
                    tgt = world.units.get(tid)
                    if tgt is not None:
                        if tgt.inside and not allow_vanished:
                            continue
                        t_owner, t_kind = tgt.owner, tgt.kind
                    elif allow_vanished and tid in mem:
                        contact = mem[tid]
                        t_owner, t_kind = contact.owner, contact.kind
                    else:
                        continue
                    if t_owner not in world.players or world.allied(u.owner, t_owner):
                        continue
                    tspec = _spec(world, t_owner, t_kind)
                    if tspec is not None and not tspec.footprint and _unit_category(tspec) in WORKER_CATEGORIES:
                        pursuing_worker = True
                        break
                exposures.append({
                    "id": u.id,
                    "owner": u.owner,
                    "kind": u.kind,
                    "order_verb": u.order.verb,
                    "building_kinds": sorted(threats),
                    "building_owners": sorted(threat_owners),
                    "pursuing_worker": pursuing_worker,
                })

        if first:
            self._hz, self._seed, self._seats = world.hz, world.seed, tuple(sorted(world.players))
            self._ram_policy = policy
            self._world = weakref.ref(world)
            self._config = _config_digest(world)
            self._history_ok = bool(world.trace)
        self._extend_history(world)
        self._samples.append({
            "tick": world.tick,
            "exposures": exposures,
            "rams": rams,
            "siege": siege,
        })

    def _extend_history(self, world: World) -> None:
        """Hash only newly appended events; a disabled, shortened or rewritten log ends verification."""
        if not self._history_ok:
            return
        events = world.events
        if (
            not world.trace
            or len(events) < self._cursor
            or (self._cursor and events[self._cursor - 1] is not self._last_event)
        ):
            self._history_ok = False
            return
        for idx in range(self._cursor, len(events)):
            _feed_event(self._events, events[idx])
        self._cursor = len(events)
        self._last_event = events[-1] if events else None

    def export(self) -> dict:
        samples = [
            {
                "tick": row["tick"],
                "exposures": [dict(item) for item in row["exposures"]],
                "rams": [dict(item) for item in row["rams"]],
                "siege": [dict(item) for item in row["siege"]],
            }
            for row in self._samples
        ]
        binding = None
        if samples:
            world = self._world() if self._world is not None else None
            last = samples[-1]["tick"]
            end = _end_digest(world) if world is not None and world.tick == last else None
            rows_digest = _digest(samples)
            binding = {
                "config": self._config,
                "ram_catalog": self._ram_policy["index"],
                "ram_policy": dict(self._ram_policy),
                "ram_policy_digest": _digest([self._ram_policy, rows_digest]),
                "event_count": self._cursor if self._history_ok else None,
                "event_digest": self._events.hexdigest() if self._history_ok else None,
                "end_tick": last if end is not None else None,
                "end_state": end,
                "samples_digest": rows_digest,
            }
        return {
            "schema": SAMPLE_SCHEMA,
            "hz": self._hz,
            "seed": self._seed,
            "seats": list(self._seats) if self._seats is not None else [],
            "binding": binding,
            "samples": samples,
        }


def _check_binding(world: World, doc: dict, *, trace_ok: bool) -> dict:
    """Reject samples bound to another world; report what could not be verified as unknown."""
    binding = doc.get("binding")
    if binding is None:
        return {"status": "unbound", "unverified": ["config", "event_history", "end_state"]}
    keys = ("config", "event_count", "event_digest", "end_tick", "end_state", "samples_digest")
    if not isinstance(binding, dict) or any(k not in binding for k in keys):
        raise ValueError("sample binding is malformed")
    if binding["samples_digest"] != _digest(doc["samples"]):
        raise ValueError("sample rows do not match their binding")
    if binding["config"] != _config_digest(world):
        raise ValueError("samples come from a world with different rules, map, seats, limits or modules")
    unverified = []
    count = binding["event_count"]
    if count is None or not trace_ok:
        unverified.append("event_history")
    else:
        if type(count) is not int or not 0 <= count <= len(world.events):
            raise ValueError("sample event history does not match world.events")
        hasher = hashlib.sha256()
        for idx in range(count):
            _feed_event(hasher, world.events[idx])
        if hasher.hexdigest() != binding["event_digest"]:
            raise ValueError("sample event history does not match world.events (different layout, orders or end)")
    if binding["end_state"] is None or binding["end_tick"] != world.tick:
        unverified.append("end_state")
    else:
        if not doc["samples"] or doc["samples"][-1].get("tick") != binding["end_tick"]:
            raise ValueError("sample rows do not match their binding")
        if binding["end_state"] != _end_digest(world):
            raise ValueError("sample end state does not match world (different layout, orders or end)")
    return {"status": "unknown" if unverified else "verified", "unverified": unverified}


def _check_sample_units(rows: list[dict], registry: dict[int, dict]) -> None:
    """Every sampled unit must exist in the event registry with the same owner, kind and lifetime."""
    for row in rows:
        tick = row["tick"]
        for group in (row["exposures"], row["rams"], row["siege"]):
            for item in group:
                ent = registry.get(item.get("id"))
                if (
                    ent is None
                    or ent["owner"] != item["owner"]
                    or (item.get("kind") is not None and item["kind"] not in ent["kinds_seen"])
                    or tick < ent["spawn_tick"]
                    or (ent["end_tick"] is not None and tick > ent["end_tick"])
                ):
                    raise ValueError(f"sample at tick {tick} does not match the world's unit history: {item!r}")


def _normalize_samples(world: World, samples, *, trace_ok: bool, catalog=None) -> tuple[dict, list[dict]]:
    if samples is None:
        return (
            {
                "provided": False,
                "binding": None,
                "sample_count": 0,
                "ticks": [],
                "coverage": "none",
                "complete_tick_coverage": False,
            },
            [],
        )

    if isinstance(samples, RaidSampler):
        doc = samples.export()
    elif isinstance(samples, dict):
        if samples.get("schema") != SAMPLE_SCHEMA:
            raise ValueError(f"expected sample schema {SAMPLE_SCHEMA!r}")
        doc = samples
    elif isinstance(samples, Sequence) and not isinstance(samples, (str, bytes)):
        doc = {"samples": list(samples)}
    else:
        raise TypeError("samples must be a RaidSampler, exported sample dict, sequence of sample dicts, or None")

    expected_catalog = catalog.digest if catalog is not None else None
    binding = doc.get("binding")
    if binding is not None and not isinstance(binding, dict):
        raise ValueError("sample binding is malformed")
    if doc.get("samples") and (binding or {}).get("ram_catalog") != expected_catalog:
        raise ValueError("sample ram catalog differs from report")
    if doc.get("hz") is not None and doc["hz"] != world.hz:
        raise ValueError(f"sample hz {doc['hz']} != world.hz {world.hz}")
    if doc.get("seed") is not None and doc["seed"] != world.seed:
        raise ValueError(f"sample seed {doc['seed']} != world.seed {world.seed}")
    if doc.get("seats") and tuple(doc["seats"]) != tuple(sorted(world.players)):
        raise ValueError("sample seats do not match world players")
    raw_rows = doc.get("samples")
    if not isinstance(raw_rows, list):
        raise ValueError("samples['samples'] must be a list")

    rows: list[dict] = []
    prev_tick = -1
    valid_seats = set(world.players)
    for row in raw_rows:
        if not isinstance(row, dict) or "tick" not in row:
            raise ValueError("each sample must be a dict with 'tick'")
        tick = integer(row["tick"], 0)
        if tick > world.tick:
            raise ValueError(f"sample tick {tick} exceeds world.tick {world.tick}")
        if tick <= prev_tick:
            raise ValueError(f"sample ticks must be strictly increasing; got {tick} after {prev_tick}")
        prev_tick = tick
        exposures = row.get("exposures", ())
        rams = row.get("rams", ())
        siege = row.get("siege", ())
        if not all(isinstance(g, (list, tuple)) for g in (exposures, rams, siege)):
            raise ValueError("sample exposures, rams, and siege must be sequences")
        for group in (exposures, rams, siege):
            for item in group:
                if not isinstance(item, dict) or item.get("owner") not in valid_seats:
                    raise ValueError(f"sample entry references unknown seat: {item!r}")
        rows.append({"tick": tick, "exposures": list(exposures), "rams": list(rams),
                     "siege": list(siege), "_has_siege": "siege" in row, "_has_rams": "rams" in row})

    source = binding or {}
    policy = source.get("ram_policy")
    if "ram_policy" in source or "ram_policy_digest" in source:
        if (not isinstance(policy, dict) or policy.get("index") != expected_catalog or
                source.get("ram_policy_digest") != _digest([policy, source.get("samples_digest")])):
            raise ValueError("sample ram classification does not match its binding")
    binding = _check_binding(world, doc, trace_ok=trace_ok) if rows else None
    ticks = [r["tick"] for r in rows]
    complete_cov = ticks == list(range(0, world.tick + 1))
    coverage = "empty" if not ticks else ("every_tick" if complete_cov else ("single_point" if len(ticks) == 1 else "periodic"))
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    uniform_step = gaps[0] if gaps and len(set(gaps)) == 1 else None
    meta = {
        "provided": bool(ticks),
        "binding": binding,
        "ram_classification": {"report": _ram_policy(catalog),
                               "source": policy or (
                                   "unbound" if not source else
                                   "legacy_catalog_unspecified" if "ram_catalog" in source else "legacy_pre_catalog")},
        "sample_count": len(ticks),
        "ticks": ticks,
        "min_tick": ticks[0] if ticks else None,
        "max_tick": ticks[-1] if ticks else None,
        "uniform_step_ticks": uniform_step,
        "coverage": coverage,
        "complete_tick_coverage": complete_cov,
    }
    return meta, rows


def _new_siege_tracker(uid: int, ent: dict) -> dict:
    return {
        "id": uid, "owner": ent["owner"], "spawn_kind": ent["spawn_kind"], "final_kind": ent["kind"],
        "spawn_tick": ent["spawn_tick"], "death_tick": None, "death_reason": None, "removed_tick": None,
        "accepted_orders": 0, "accepted_non_idle_orders": 0, "accepted_by_verb": Counter(),
        "attack_building_orders": 0, "attack_enemy_building_orders": 0,
        "attack_unit_orders": 0, "attack_unknown_target_orders": 0,
        "rejected_orders": 0, "rejected_by_reason": Counter(),
        "start_events": 0, "arrive_events": 0, "blocked_events": 0, "sidestep_events": 0,
        "boarded_events": 0, "unloaded_events": 0,
        "fire_events": 0, "fire_at_building_events": 0, "fire_at_enemy_building_events": 0,
        "miss_events": 0, "miss_on_vanished_target_events": 0,
        "enemy_building_damage": _new_dmg(), "friendly_building_damage": _new_dmg(),
        "enemy_non_building_damage": _new_dmg(), "friendly_non_building_damage": _new_dmg(),
        "by_building_kind": defaultdict(_new_dmg), "by_building_category": defaultdict(_new_dmg),
        "enemy_buildings_killed_direct": 0, "friendly_buildings_killed_direct": 0,
        "first_enemy_building_damage_tick": None, "last_enemy_building_damage_tick": None,
    }


def _new_player_state() -> dict:
    return {
        # Building fire dealt
        "bf_dealt_total": _new_dmg(), "bf_dealt_enemy": _new_dmg(), "bf_dealt_friendly": _new_dmg(),
        "bf_dealt_direct": _new_dmg(), "bf_dealt_splash": _new_dmg(),
        "bf_dealt_by_bkind": defaultdict(_new_dmg), "bf_dealt_enemy_by_bkind": defaultdict(_new_dmg),
        "bf_dealt_by_vcat": defaultdict(_new_dmg), "bf_dealt_by_vkind": defaultdict(_new_dmg),
        "bf_dealt_by_vplayer": defaultdict(_new_dmg),
        "bf_kills_direct_enemy": 0, "bf_kills_direct_friendly": 0,
        "bf_kills_direct_sole": 0, "bf_kills_direct_multi_building": 0, "bf_kills_direct_multi_source": 0,
        "bf_kills_direct_by_bkind": Counter(), "bf_kills_direct_by_vcat": Counter(),
        "bf_kills_direct_by_vkind": Counter(), "bf_kills_direct_by_vplayer": Counter(),
        "bf_kills_assisted_enemy_victims": set(), "bf_kills_assisted_friendly_victims": set(),
        "bf_kills_carrier_lost_enemy": 0, "bf_kills_carrier_lost_friendly": 0,
        # Building fire taken
        "bf_taken_total": _new_dmg(), "bf_taken_from_enemy": _new_dmg(),
        "bf_taken_from_friendly": _new_dmg(), "bf_taken_from_unknown": _new_dmg(),
        "bf_taken_direct": _new_dmg(), "bf_taken_splash": _new_dmg(),
        "bf_taken_by_bkind": defaultdict(_new_dmg), "bf_taken_from_enemy_by_bkind": defaultdict(_new_dmg),
        "bf_taken_by_vcat": defaultdict(_new_dmg), "bf_taken_by_vkind": defaultdict(_new_dmg),
        "bf_taken_by_aplayer": defaultdict(_new_dmg),
        "bf_deaths_direct_enemy": 0, "bf_deaths_direct_friendly": 0,
        "bf_deaths_direct_sole": 0, "bf_deaths_direct_multi_building": 0, "bf_deaths_direct_multi_source": 0,
        "bf_deaths_direct_by_bkind": Counter(), "bf_deaths_direct_by_vcat": Counter(),
        "bf_deaths_direct_by_vkind": Counter(), "bf_deaths_direct_by_aplayer": Counter(),
        "bf_deaths_assisted_enemy": 0, "bf_deaths_assisted_friendly": 0,
        "bf_deaths_carrier_lost_enemy": 0, "bf_deaths_carrier_lost_friendly": 0,
        "bf_deaths_enemy_active_attack_worker": 0, "bf_deaths_enemy_active_attack_worker_by_vkind": Counter(),
        # Raid target damage dealt (all sources)
        "raid_dealt_enemy_total": _new_dmg(), "raid_dealt_enemy_direct": _new_dmg(), "raid_dealt_enemy_splash": _new_dmg(),
        "raid_dealt_enemy_by_cat": defaultdict(_new_dmg), "raid_dealt_enemy_by_kind": defaultdict(_new_dmg),
        "raid_dealt_enemy_by_akind": defaultdict(_new_dmg), "raid_dealt_enemy_by_vplayer": defaultdict(_new_dmg),
        "raid_dealt_friendly_total": _new_dmg(), "raid_dealt_friendly_splash": _new_dmg(),
        "raid_dealt_friendly_by_cat": defaultdict(_new_dmg), "raid_dealt_friendly_by_kind": defaultdict(_new_dmg),
        "raid_kills_enemy_by_cat": Counter(), "raid_kills_enemy_by_kind": Counter(),
        "raid_kills_friendly_by_cat": Counter(), "raid_kills_friendly_by_kind": Counter(),
        "raid_carrier_lost_enemy_by_cat": Counter(), "raid_carrier_lost_friendly_by_cat": Counter(),
        # Raid target damage taken (all sources)
        "raid_taken_enemy_total": _new_dmg(), "raid_taken_enemy_direct": _new_dmg(), "raid_taken_enemy_splash": _new_dmg(),
        "raid_taken_enemy_by_cat": defaultdict(_new_dmg), "raid_taken_enemy_by_kind": defaultdict(_new_dmg),
        "raid_taken_enemy_by_akind": defaultdict(_new_dmg), "raid_taken_enemy_by_aplayer": defaultdict(_new_dmg),
        "raid_taken_friendly_total": _new_dmg(), "raid_taken_friendly_splash": _new_dmg(),
        "raid_taken_friendly_by_cat": defaultdict(_new_dmg), "raid_taken_friendly_by_kind": defaultdict(_new_dmg),
        "raid_deaths_enemy_by_cat": Counter(), "raid_deaths_enemy_by_kind": Counter(),
        "raid_deaths_friendly_by_cat": Counter(), "raid_deaths_friendly_by_kind": Counter(),
        "raid_carrier_lost_taken_enemy_by_cat": Counter(), "raid_carrier_lost_taken_friendly_by_cat": Counter(),
        # Audit / auxiliary signals
        "deaths_total": 0, "deaths_by_attribution": Counter(),
        "miss_total": 0, "miss_on_vanished_target": 0,
        "heal_events_received": 0, "repair_events_received": 0,
    }


def _replay_trace(world: World, classify, ram_kinds: frozenset[str], errors: list[dict], unknowns: list[dict]) -> dict:
    player_ids = sorted(world.players)
    ps = {pid: _new_player_state() for pid in player_ids}
    researched = {pid: _initial_techs(world, world.players[pid].slot) for pid in player_ids}
    registry: dict[int, dict] = {}
    siege_trackers: dict[int, dict] = {}
    ram_ids_by_owner: dict[int, list[int]] = defaultdict(list)
    siege_ids_by_owner: dict[int, list[int]] = defaultdict(list)

    use_relations = world.systems is not None and world.systems.relations is not None
    active_pacts: set[tuple[int, int]] = set()

    fire_targets: dict[tuple[int, int], set[int]] = defaultdict(set)
    fire_shots: Counter[tuple[int, int, int]] = Counter()
    miss_counts: Counter[tuple[int, int, int]] = Counter()
    direct_used: Counter[tuple[int, int, int]] = Counter()
    last_weapon: dict[tuple[int, int, int], str] = {}
    victim_hits: dict[int, list[dict]] = defaultdict(list)
    # Tracks units whose latest accepted order was `attack` on an enemy worker.
    active_attack_worker_order: set[int] = set()

    unknown_source_dmg = _new_dmg()
    unknown_target_dmg = _new_dmg()
    unknown_source_dmg_events = 0
    unknown_target_dmg_events = 0
    unknown_killer_deaths = 0
    unknown_victim_deaths = 0

    def is_allied(a: int, b: int) -> bool:
        if a == b:
            return True
        if use_relations:
            if world.players[a].slot.side == world.players[b].slot.side:
                return True
            return ((a, b) if a < b else (b, a)) in active_pacts
        return world.allied(a, b)

    def ensure_siege_tracker(uid: int) -> dict | None:
        ent = registry.get(uid)
        if ent is None:
            return None
        is_ram = bool(ent["kinds_seen"] & ram_kinds)
        spec = _spec(world, ent["owner"], ent["kind"])
        spawn_spec = _spec(world, ent["owner"], ent["spawn_kind"])
        is_siege = is_ram or (spec is not None and spec.group == "siege") or (spawn_spec is not None and spawn_spec.group == "siege")
        if not is_siege:
            return None
        tr = siege_trackers.get(uid)
        if tr is None:
            tr = _new_siege_tracker(uid, ent)
            siege_trackers[uid] = tr
            siege_ids_by_owner[ent["owner"]].append(uid)
        if is_ram and uid not in ram_ids_by_owner[ent["owner"]]:
            ram_ids_by_owner[ent["owner"]].append(uid)
        tr["final_kind"] = ent["kind"]
        return tr

    for ev in world.events:
        if not isinstance(ev, dict):
            errors.append({"code": "invalid_event", "detail": f"non-dict event: {ev!r}"})
            continue
        etype, tick, actor = ev.get("event"), ev.get("tick", 0), ev.get("actor", 0)

        if etype == "spawn":
            owner, kind = ev.get("owner"), ev.get("kind_name")
            if owner not in ps:
                errors.append({"code": "unknown_owner", "detail": f"spawn {actor} has unknown owner {owner}"})
                continue
            registry[actor] = {
                "id": actor, "owner": owner, "kind": kind, "spawn_kind": kind,
                "kinds_seen": {kind} if kind else set(), "spawn_tick": tick, "end_tick": None,
                "foundation": bool(ev.get("foundation", False)), "alive": True, "inside": False, "removed": False,
            }
            ensure_siege_tracker(actor)

        elif etype == "constructed":
            ent = registry.get(actor)
            if ent is not None:
                ent["foundation"] = False

        elif etype == "researched":
            owner, item = ev.get("owner"), ev.get("item")
            if owner not in ps:
                errors.append({"code": "unknown_owner", "detail": f"researched {item!r} has unknown owner {owner}"})
                continue
            researched[owner].append(item)
            try:
                aliases = world.rules.profile(world.players[owner].slot.civ, researched[owner])[4]
            except ValueError as exc:
                errors.append({"code": "invalid_tech_profile", "detail": str(exc)})
                aliases = {}
            for uid, ent in registry.items():
                if ent["alive"] and ent["owner"] == owner:
                    new_kind = aliases.get(ent["kind"], ent["kind"])
                    if new_kind != ent["kind"]:
                        ent["kind"] = new_kind
                        ent["kinds_seen"].add(new_kind)
                        ensure_siege_tracker(uid)

        elif etype == "pact_began":
            a, b = ev.get("owner"), ev.get("peer")
            if a in ps and b in ps and a != b:
                active_pacts.add((a, b) if a < b else (b, a))

        elif etype == "pact_ended":
            a, b = ev.get("owner"), ev.get("peer")
            if a in ps and b in ps and a != b:
                active_pacts.discard((a, b) if a < b else (b, a))

        elif etype == "boarded":
            if actor in registry:
                registry[actor]["inside"] = True
            if actor in siege_trackers:
                siege_trackers[actor]["boarded_events"] += 1

        elif etype == "unloaded":
            if actor in registry:
                registry[actor]["inside"] = False
            if actor in siege_trackers:
                siege_trackers[actor]["unloaded_events"] += 1

        elif etype == "build_cancelled":
            if actor in registry and not ev.get("renewing"):
                registry[actor]["alive"] = False
                registry[actor]["removed"] = True
                registry[actor]["end_tick"] = tick

        elif etype == "removed":
            if actor in registry:
                registry[actor]["alive"] = False
                registry[actor]["removed"] = True
                registry[actor]["inside"] = False
                registry[actor]["end_tick"] = tick
            if actor in siege_trackers:
                siege_trackers[actor]["removed_tick"] = tick

        elif etype == "accepted":
            owner, verb, target = ev.get("owner"), ev.get("verb", ""), ev.get("target", 0)
            t_ent = registry.get(target)
            if verb == "attack" and owner in ps and t_ent is not None and not is_allied(owner, t_ent["owner"]):
                if classify(t_ent["owner"], t_ent["kind"]) in WORKER_CATEGORIES:
                    active_attack_worker_order.add(actor)
                else:
                    active_attack_worker_order.discard(actor)
            else:
                active_attack_worker_order.discard(actor)

            tr = siege_trackers.get(actor)
            if tr is not None:
                tr["accepted_orders"] += 1
                tr["accepted_by_verb"][verb] += 1
                if verb != "idle":
                    tr["accepted_non_idle_orders"] += 1
                if verb == "attack":
                    if t_ent is None:
                        tr["attack_unknown_target_orders"] += 1
                    else:
                        t_spec = _spec(world, t_ent["owner"], t_ent["kind"])
                        if t_spec is not None and t_spec.footprint:
                            tr["attack_building_orders"] += 1
                            if owner in ps and not is_allied(owner, t_ent["owner"]):
                                tr["attack_enemy_building_orders"] += 1
                        else:
                            tr["attack_unit_orders"] += 1

        elif etype == "rejected":
            tr = siege_trackers.get(actor)
            if tr is not None:
                tr["rejected_orders"] += 1
                tr["rejected_by_reason"][ev.get("reason") or "rejected"] += 1

        elif etype in ("start", "arrive", "blocked", "sidestep"):
            tr = siege_trackers.get(actor)
            if tr is not None:
                tr[f"{etype}_events"] += 1

        elif etype == "heal":
            t_ent = registry.get(ev.get("target"))
            if t_ent is not None and t_ent["owner"] in ps:
                ps[t_ent["owner"]]["heal_events_received"] += 1

        elif etype == "repaired":
            t_ent = registry.get(actor)
            if t_ent is not None and t_ent["owner"] in ps:
                ps[t_ent["owner"]]["repair_events_received"] += 1

        elif etype == "fire":
            target = ev.get("target")
            impact = ev.get("impact", tick)
            shots = ev.get("shots", 1)
            shots_n = int(shots) if type(shots) is int and shots > 0 else 1
            if target is not None:
                fire_targets[(impact, actor)].add(target)
                fire_shots[(impact, actor, target)] += shots_n
            tr = siege_trackers.get(actor)
            if tr is not None:
                tr["fire_events"] += 1
                t_ent = registry.get(target)
                if t_ent is not None:
                    t_spec = _spec(world, t_ent["owner"], t_ent["kind"])
                    if t_spec is not None and t_spec.footprint:
                        tr["fire_at_building_events"] += 1
                        if not is_allied(tr["owner"], t_ent["owner"]):
                            tr["fire_at_enemy_building_events"] += 1

        elif etype == "miss":
            target = ev.get("target")
            if target is not None:
                miss_counts[(tick, actor, target)] += 1
            a_ent, t_ent = registry.get(actor), registry.get(target)
            vanished = (t_ent is None) or (not t_ent["alive"]) or t_ent["inside"]
            if a_ent is not None and a_ent["owner"] in ps:
                ps[a_ent["owner"]]["miss_total"] += 1
                if vanished:
                    ps[a_ent["owner"]]["miss_on_vanished_target"] += 1
            tr = siege_trackers.get(actor)
            if tr is not None:
                tr["miss_events"] += 1
                if vanished:
                    tr["miss_on_vanished_target_events"] += 1

        elif etype == "damage":
            a_ent = registry.get(actor)
            a_owner = a_ent["owner"] if a_ent is not None else None
            weapon = ev.get("weapon") or (a_ent["kind"] if a_ent is not None else "unknown")
            a_spec = _spec(world, a_owner, weapon)
            a_is_building = bool(a_spec.footprint) if a_spec is not None else None
            tr = siege_trackers.get(actor)

            for target_id, raw_act, raw_ovk, rem_hp, explicit_splash, multi_sec in _damage_entries(ev):
                bad_num = (
                    type(raw_act) not in (int, float) or type(raw_ovk) not in (int, float)
                    or not isfinite(raw_act) or not isfinite(raw_ovk) or raw_act < 0 or raw_ovk < 0
                    or (rem_hp is not None and (type(rem_hp) not in (int, float) or not isfinite(rem_hp) or rem_hp < 0))
                )
                if bad_num:
                    errors.append({"code": "invalid_damage_event", "detail": f"invalid damage at tick {tick}: actor={actor}, target={target_id}"})
                    continue

                actual, overkill = float(raw_act), float(raw_ovk)
                v_ent = registry.get(target_id)
                if v_ent is None:
                    _add_dmg(unknown_target_dmg, actual, overkill)
                    unknown_target_dmg_events += 1
                    continue

                v_owner, v_kind = v_ent["owner"], v_ent["kind"]
                v_cat = classify(v_owner, v_kind)
                v_is_building = v_cat in BUILDING_CATEGORIES

                if explicit_splash is not None:
                    is_splash = bool(explicit_splash)
                elif multi_sec:
                    is_splash = True
                elif (tick, actor) in fire_targets:
                    if target_id not in fire_targets[(tick, actor)]:
                        is_splash = True
                    else:
                        budget = max(0, fire_shots[(tick, actor, target_id)] - miss_counts[(tick, actor, target_id)])
                        if direct_used[(tick, actor, target_id)] < budget:
                            direct_used[(tick, actor, target_id)] += 1
                            is_splash = False
                        else:
                            is_splash = True
                else:
                    is_splash = False

                if a_owner is None:
                    _add_dmg(unknown_source_dmg, actual, overkill)
                    unknown_source_dmg_events += 1
                    friendly, aplayer_key = None, "unknown"
                else:
                    friendly, aplayer_key = is_allied(a_owner, v_owner), str(a_owner)
                    last_weapon[(tick, actor, target_id)] = weapon

                if actual > 0:
                    victim_hits[target_id].append({
                        "a_id": actor, "a_owner": a_owner, "a_kind": weapon,
                        "a_is_building": a_is_building, "friendly": friendly,
                        "actual": actual, "splash": is_splash, "tick": tick,
                    })

                vrow = ps[v_owner]

                if a_is_building is True:
                    if a_owner is not None:
                        arow = ps[a_owner]
                        for b in (
                            arow["bf_dealt_total"], arow["bf_dealt_friendly" if friendly else "bf_dealt_enemy"],
                            arow["bf_dealt_splash" if is_splash else "bf_dealt_direct"],
                            arow["bf_dealt_by_bkind"][weapon], arow["bf_dealt_by_vcat"][v_cat],
                            arow["bf_dealt_by_vkind"][v_kind], arow["bf_dealt_by_vplayer"][str(v_owner)],
                        ):
                            _add_dmg(b, actual, overkill)
                        if not friendly:
                            _add_dmg(arow["bf_dealt_enemy_by_bkind"][weapon], actual, overkill)
                    for b in (
                        vrow["bf_taken_total"], vrow["bf_taken_splash" if is_splash else "bf_taken_direct"],
                        vrow["bf_taken_by_bkind"][weapon], vrow["bf_taken_by_vcat"][v_cat],
                        vrow["bf_taken_by_vkind"][v_kind], vrow["bf_taken_by_aplayer"][aplayer_key],
                    ):
                        _add_dmg(b, actual, overkill)
                    if friendly is True:
                        _add_dmg(vrow["bf_taken_from_friendly"], actual, overkill)
                    elif friendly is False:
                        _add_dmg(vrow["bf_taken_from_enemy"], actual, overkill)
                        _add_dmg(vrow["bf_taken_from_enemy_by_bkind"][weapon], actual, overkill)
                    else:
                        _add_dmg(vrow["bf_taken_from_unknown"], actual, overkill)

                if a_owner is not None:
                    arow = ps[a_owner]
                    if friendly:
                        for b in (
                            arow["raid_dealt_friendly_total"], arow["raid_dealt_friendly_by_cat"][v_cat],
                            arow["raid_dealt_friendly_by_kind"][v_kind],
                            vrow["raid_taken_friendly_total"], vrow["raid_taken_friendly_by_cat"][v_cat],
                            vrow["raid_taken_friendly_by_kind"][v_kind],
                        ):
                            _add_dmg(b, actual, overkill)
                        if is_splash:
                            _add_dmg(arow["raid_dealt_friendly_splash"], actual, overkill)
                            _add_dmg(vrow["raid_taken_friendly_splash"], actual, overkill)
                    else:
                        for b in (
                            arow["raid_dealt_enemy_total"],
                            arow["raid_dealt_enemy_splash" if is_splash else "raid_dealt_enemy_direct"],
                            arow["raid_dealt_enemy_by_cat"][v_cat], arow["raid_dealt_enemy_by_kind"][v_kind],
                            arow["raid_dealt_enemy_by_akind"][weapon], arow["raid_dealt_enemy_by_vplayer"][str(v_owner)],
                            vrow["raid_taken_enemy_total"],
                            vrow["raid_taken_enemy_splash" if is_splash else "raid_taken_enemy_direct"],
                            vrow["raid_taken_enemy_by_cat"][v_cat], vrow["raid_taken_enemy_by_kind"][v_kind],
                            vrow["raid_taken_enemy_by_akind"][weapon], vrow["raid_taken_enemy_by_aplayer"][aplayer_key],
                        ):
                            _add_dmg(b, actual, overkill)

                if tr is not None:
                    if v_is_building:
                        if friendly:
                            _add_dmg(tr["friendly_building_damage"], actual, overkill)
                        else:
                            _add_dmg(tr["enemy_building_damage"], actual, overkill)
                            _add_dmg(tr["by_building_kind"][v_kind], actual, overkill)
                            _add_dmg(tr["by_building_category"][v_cat], actual, overkill)
                            if actual > 0:
                                if tr["first_enemy_building_damage_tick"] is None:
                                    tr["first_enemy_building_damage_tick"] = tick
                                tr["last_enemy_building_damage_tick"] = tick
                    else:
                        _add_dmg(tr["friendly_non_building_damage" if friendly else "enemy_non_building_damage"], actual, overkill)

        elif etype == "death":
            owner, kind, reason, source = ev.get("owner"), ev.get("kind_name"), ev.get("reason", "combat"), ev.get("source", 0)
            v_ent = registry.get(actor)
            if v_ent is None or owner not in ps:
                unknown_victim_deaths += 1
                continue
            v_ent["alive"] = False
            v_ent["inside"] = False
            v_ent["end_tick"] = tick
            v_kind = kind or v_ent["kind"]
            v_cat = classify(owner, v_kind)
            vrow = ps[owner]
            vrow["deaths_total"] += 1

            v_tr = siege_trackers.get(actor)
            if v_tr is not None:
                v_tr["death_tick"] = tick
                v_tr["death_reason"] = reason

            k_ent = registry.get(source)
            k_owner = k_ent["owner"] if k_ent is not None else None
            k_kind = last_weapon.get((tick, source, actor), k_ent["kind"]) if k_ent is not None else "unknown"
            k_spec = _spec(world, k_owner, k_kind) if k_ent is not None else None
            k_is_building = bool(k_spec.footprint) if k_spec is not None else None
            k_friendly = is_allied(k_owner, owner) if k_owner is not None else None

            contributors = victim_hits.get(actor, ())
            b_contribs = [c for c in contributors if c["a_is_building"] is True]
            nb_contribs = [c for c in contributors if c["a_is_building"] is False]
            unk_contribs = [c for c in contributors if c["a_owner"] is None]
            distinct_b_sources = {c["a_id"] for c in b_contribs}

            if reason != "combat":
                attr = reason if reason == "carrier_lost" else f"other:{reason}"
            elif k_ent is None:
                attr = "unknown_source"
                unknown_killer_deaths += 1
            elif k_is_building is True:
                if not nb_contribs and not unk_contribs and len(distinct_b_sources) <= 1:
                    attr = "building_direct_sole"
                elif not nb_contribs and not unk_contribs:
                    attr = "building_direct_multi_building"
                else:
                    attr = "building_direct_multi_source"
            else:
                attr = "building_assisted_unit_kill" if b_contribs else "unit_only"
            vrow["deaths_by_attribution"][attr] += 1

            if k_owner is not None:
                krow = ps[k_owner]
                if reason == "combat":
                    if k_friendly:
                        krow["raid_kills_friendly_by_cat"][v_cat] += 1
                        krow["raid_kills_friendly_by_kind"][v_kind] += 1
                        vrow["raid_deaths_friendly_by_cat"][v_cat] += 1
                        vrow["raid_deaths_friendly_by_kind"][v_kind] += 1
                    else:
                        krow["raid_kills_enemy_by_cat"][v_cat] += 1
                        krow["raid_kills_enemy_by_kind"][v_kind] += 1
                        vrow["raid_deaths_enemy_by_cat"][v_cat] += 1
                        vrow["raid_deaths_enemy_by_kind"][v_kind] += 1
                elif reason == "carrier_lost":
                    if k_friendly:
                        krow["raid_carrier_lost_friendly_by_cat"][v_cat] += 1
                        vrow["raid_carrier_lost_taken_friendly_by_cat"][v_cat] += 1
                    else:
                        krow["raid_carrier_lost_enemy_by_cat"][v_cat] += 1
                        vrow["raid_carrier_lost_taken_enemy_by_cat"][v_cat] += 1

                k_tr = siege_trackers.get(source)
                if k_tr is not None and reason == "combat" and v_cat in BUILDING_CATEGORIES:
                    if k_friendly:
                        k_tr["friendly_buildings_killed_direct"] += 1
                    else:
                        k_tr["enemy_buildings_killed_direct"] += 1

                if k_is_building is True:
                    if reason == "combat":
                        if k_friendly:
                            krow["bf_kills_direct_friendly"] += 1
                            vrow["bf_deaths_direct_friendly"] += 1
                        else:
                            krow["bf_kills_direct_enemy"] += 1
                            krow["bf_kills_direct_by_bkind"][k_kind] += 1
                            krow["bf_kills_direct_by_vcat"][v_cat] += 1
                            krow["bf_kills_direct_by_vkind"][v_kind] += 1
                            krow["bf_kills_direct_by_vplayer"][str(owner)] += 1
                            vrow["bf_deaths_direct_enemy"] += 1
                            vrow["bf_deaths_direct_by_bkind"][k_kind] += 1
                            vrow["bf_deaths_direct_by_vcat"][v_cat] += 1
                            vrow["bf_deaths_direct_by_vkind"][v_kind] += 1
                            vrow["bf_deaths_direct_by_aplayer"][str(k_owner)] += 1
                            sub = {
                                "building_direct_sole": "direct_sole",
                                "building_direct_multi_building": "direct_multi_building",
                            }.get(attr, "direct_multi_source")
                            krow[f"bf_kills_{sub}"] += 1
                            vrow[f"bf_deaths_{sub}"] += 1
                            if actor in active_attack_worker_order:
                                vrow["bf_deaths_enemy_active_attack_worker"] += 1
                                vrow["bf_deaths_enemy_active_attack_worker_by_vkind"][v_kind] += 1
                    elif reason == "carrier_lost":
                        if k_friendly:
                            krow["bf_kills_carrier_lost_friendly"] += 1
                            vrow["bf_deaths_carrier_lost_friendly"] += 1
                        else:
                            krow["bf_kills_carrier_lost_enemy"] += 1
                            vrow["bf_deaths_carrier_lost_enemy"] += 1

            if reason == "combat" and k_is_building is not True and b_contribs:
                enemy_b_owners = {c["a_owner"] for c in b_contribs if c["a_owner"] is not None and c["friendly"] is False}
                friendly_b_owners = {c["a_owner"] for c in b_contribs if c["a_owner"] is not None and c["friendly"] is True}
                if enemy_b_owners:
                    vrow["bf_deaths_assisted_enemy"] += 1
                    for bo in enemy_b_owners:
                        ps[bo]["bf_kills_assisted_enemy_victims"].add(actor)
                if friendly_b_owners:
                    vrow["bf_deaths_assisted_friendly"] += 1
                    for bo in friendly_b_owners:
                        ps[bo]["bf_kills_assisted_friendly_victims"].add(actor)

    for pid in player_ids:
        if researched[pid] != world.players[pid].techs:
            errors.append({
                "code": "techs_mismatch",
                "detail": f"seat {pid} techs {world.players[pid].techs!r} != replayed {researched[pid]!r}",
            })

    for kind_name, count, reason_text in (
        ("damage_source", unknown_source_dmg_events, "damage events referenced actor=0 or an unspawned source"),
        ("damage_target", unknown_target_dmg_events, "damage events referenced an unspawned target"),
        ("death_source", unknown_killer_deaths, "combat death events referenced source=0 or an unspawned killer"),
        ("death_victim", unknown_victim_deaths, "death events referenced an unspawned victim or unknown owner"),
    ):
        if count:
            unknowns.append({"kind": kind_name, "count": count, "reason": reason_text})

    return {
        "players": ps,
        "registry": registry,
        "siege_trackers": siege_trackers,
        "ram_ids_by_owner": ram_ids_by_owner,
        "siege_ids_by_owner": siege_ids_by_owner,
        "unknown_source_damage": unknown_source_dmg,
        "unknown_target_damage": unknown_target_dmg,
    }


def _classify_sampled_rams(world, meta, rows, kinds, registry):
    """Validate original rows first; re-filter the separate all-siege evidence only when complete."""
    if not rows:
        return
    info, binding = meta["ram_classification"], meta["binding"]
    recorded = info["source"] == info["report"]
    manual = binding["status"] == "unbound"
    types = [world.rules.types, *(p.types for p in world.players.values())]
    siege_kinds = {n for pool in types for n, spec in pool.items()
                   if spec.group == "siege" and not spec.footprint}

    def valid(entry):
        verb = entry.get("order_verb")
        return (type(entry.get("id")) is int and type(entry.get("owner")) is int
                and isinstance(entry.get("kind"), str) and isinstance(verb, str)
                and verb in PERSISTENT_VERBS and type(entry.get("inside")) is bool
                and type(entry.get("blocked")) is bool)

    def covered(column, wanted, *, project=False):
        # Check the full all-siege cohort independently of the ram projection. An
        # invalid/missing mangonel must not invalidate a complete ram observation.
        possible = [e for e in (registry or {}).values() if e["kinds_seen"] & wanted]
        for row in rows:
            if not row["_has_" + column]:
                return False
            t = row["tick"]
            entries = row[column]
            if project:
                entries = [e for e in entries if e.get("kind") in wanted]
            if any(not valid(e) or e["kind"] not in wanted for e in entries):
                return False
            ids = {e["id"] for e in entries}
            if len(ids) != len(entries):
                return False
            if t == world.tick:
                units = {u.id: u for u in world.units.values() if u.kind in wanted}
                if ids != units.keys() or any(
                        (e["owner"], e["kind"], e["order_verb"], e["inside"], e["blocked"]) !=
                        (u.owner, u.kind, u.order.verb, bool(u.inside), bool(u.blocked))
                        for e in entries for u in [units[e["id"]]]):
                    return False
            elif registry is not None:
                # A manual sample can precede a same-tick spawn/removal. A current
                # sampler records its policy; legacy migrations decline ambiguous gaps.
                live = {e["id"] for e in possible if e["spawn_tick"] <= t and
                        (e["end_tick"] is None or t <= e["end_tick"])}
                certain = {e["id"] for e in possible if e["spawn_tick"] < t and
                           (e["end_tick"] is None or t < e["end_tick"])}
                if not ((certain if recorded else live) <= ids <= live):
                    return False
        return True

    siege_ok = covered("siege", siege_kinds)
    info["siege_coverage"] = "observed" if siege_ok else "incomplete"
    if recorded:
        ram_ok = covered("rams", kinds)
        # When both independent collections cover a unit, incompatible verbs are
        # not two valid observations. Do not select whichever favors the report.
        if ram_ok and siege_ok and kinds <= siege_kinds:
            if any(sorted(row["rams"], key=lambda e: e["id"]) !=
                   sorted((e for e in row["siege"] if e["kind"] in kinds), key=lambda e: e["id"])
                   for row in rows):
                ram_ok = siege_ok = False
                info["siege_coverage"] = "incomplete"
        info["status"] = "recorded" if ram_ok else "unknown"
    elif manual:
        ram_ok = False
        info["status"] = "unbound_observations"
        for row in rows:
            row["rams"] = [e for e in row["rams"] if valid(e) and e["kind"] in kinds]
    else:
        ram_ok = (binding["status"] == "verified" and registry is not None and kinds <= siege_kinds
                  and covered("siege", kinds, project=True))
        info["status"] = "reclassified_from_siege" if ram_ok else "unknown"
        for row in rows:
            row["rams"] = [e for e in row["siege"] if e.get("kind") in kinds] if ram_ok else []
    if not manual and not (ram_ok and siege_ok):
        binding["status"] = "unknown"
        if not ram_ok:
            binding["unverified"].append("ram_classification")
        if not siege_ok:
            binding["unverified"].append("siege_activity")


def _aggregate_samples(world: World, sample_meta: dict, sample_rows: list[dict]) -> dict:
    """Aggregate explicit external samples per seat and separately per ram / siege unit."""
    if not sample_meta["provided"]:
        return {"provided": False, "players": {}, "units_ram": {}, "units_siege": {}}

    per_player = {
        pid: {
            "unit_samples_in_enemy_building_range": 0,
            "distinct_units_in_enemy_building_range": set(),
            "by_bkind_samples": Counter(),
            "by_bkind_units": defaultdict(set),
            "by_vkind_samples": Counter(),
            "pursuing_worker_samples": 0,
            "pursuing_worker_units": set(),
            "ram_idle_samples": 0, "ram_active_samples": 0, "ram_blocked_samples": 0, "ram_inside_samples": 0,
            "siege_idle_samples": 0, "siege_active_samples": 0, "siege_blocked_samples": 0, "siege_inside_samples": 0,
        }
        for pid in sorted(world.players)
    }
    units_ram: dict[int, dict] = defaultdict(lambda: {"samples": 0, "idle": 0, "active": 0, "blocked": 0, "inside": 0})
    units_siege: dict[int, dict] = defaultdict(lambda: {"samples": 0, "idle": 0, "active": 0, "blocked": 0, "inside": 0})

    for row in sample_rows:
        for exp in row["exposures"]:
            prow = per_player[exp["owner"]]
            uid = exp["id"]
            prow["unit_samples_in_enemy_building_range"] += 1
            prow["distinct_units_in_enemy_building_range"].add(uid)
            prow["by_vkind_samples"][exp["kind"]] += 1
            for bk in exp.get("building_kinds", ()):
                prow["by_bkind_samples"][bk] += 1
                prow["by_bkind_units"][bk].add(uid)
            if exp.get("pursuing_worker"):
                prow["pursuing_worker_samples"] += 1
                prow["pursuing_worker_units"].add(uid)

        for key_name, prefix, umap in (("rams", "ram", units_ram), ("siege", "siege", units_siege)):
            for item in row[key_name]:
                prow = per_player[item["owner"]]
                u_acc = umap[item["id"]]
                inside = bool(item.get("inside"))
                blocked = bool(item.get("blocked"))
                is_idle = (not inside) and (item.get("order_verb") == "idle")
                u_acc["samples"] += 1
                if inside:
                    prow[f"{prefix}_inside_samples"] += 1
                    u_acc["inside"] += 1
                elif is_idle:
                    prow[f"{prefix}_idle_samples"] += 1
                    u_acc["idle"] += 1
                else:
                    prow[f"{prefix}_active_samples"] += 1
                    u_acc["active"] += 1
                if blocked:
                    prow[f"{prefix}_blocked_samples"] += 1
                    u_acc["blocked"] += 1

    return {"provided": True, "players": per_player, "units_ram": units_ram, "units_siege": units_siege}


def _siege_activity_status(tr: dict) -> str:
    if tr["enemy_building_damage"]["actual"] > 0:
        return "damaged_enemy_building"
    other_dmg = (
        tr["friendly_building_damage"]["actual"]
        + tr["enemy_non_building_damage"]["actual"]
        + tr["friendly_non_building_damage"]["actual"]
    )
    if other_dmg > 0:
        return "damaged_other_only"
    if tr["fire_events"] > 0:
        return "ordered_and_fired_no_damage" if tr["accepted_non_idle_orders"] > 0 else "fired_no_damage"
    if tr["accepted_non_idle_orders"] > 0:
        return "ordered_no_damage"
    if tr["rejected_orders"] > 0:
        return "rejected_only_no_damage"
    return "never_ordered_no_damage"


def _build_siege_section(
    world: World,
    pid: int,
    unit_ids: list[int],
    siege_trackers: dict[int, dict],
    living_units: list,
    ram_kinds: frozenset[str],
    sample_meta: dict,
    sample_agg: dict,
    *,
    ram_only: bool,
    trace_ok: bool,
) -> dict:
    end_units = []
    end_by_verb: Counter[str] = Counter()
    end_idle = end_blocked = end_inside = 0
    for u in sorted(living_units, key=lambda item: item.id):
        spec = _spec(world, pid, u.kind)
        if spec is None or spec.footprint:
            continue
        if (u.kind not in ram_kinds) if ram_only else (spec.group != "siege"):
            continue
        inside, verb = bool(u.inside), u.order.verb
        end_by_verb[verb] += 1
        if inside:
            end_inside += 1
        elif verb == "idle":
            end_idle += 1
        if u.blocked > 0:
            end_blocked += 1
        end_units.append({
            "id": u.id, "kind": u.kind, "hp": _num(u.hp), "max_hp": _num(spec.hp),
            "end_order_verb": verb, "end_blocked_ticks": u.blocked, "end_inside": inside,
        })

    end_snapshot = {
        "alive": len(end_units), "end_idle": end_idle, "end_blocked": end_blocked,
        "end_inside": end_inside, "by_end_order_verb": dict(sorted(end_by_verb.items())),
        "units": end_units,
    }

    prefix = "ram" if ram_only else "siege"
    classification = sample_meta.get("ram_classification", {})
    evidence = classification.get("status") if ram_only else (
        "unknown" if classification.get("siege_coverage") == "incomplete" else None)
    uncertain = evidence in ("unknown", "unbound_observations")
    if world.tick == 0:
        idle_duration = {
            "status": "zero_duration", "requires_external_sampling": False,
            "ticks": 0, "seconds": 0, "reason": "match has not advanced past tick 0",
        }
    elif uncertain and (unit_ids or end_units or not trace_ok):
        idle_duration = {"status": "unknown", "requires_external_sampling": True,
                         "idle_unit_samples": None, "active_unit_samples": None,
                         "blocked_unit_samples": None, "inside_unit_samples": None,
                         "idle_unit_seconds": None,
                         "reason": "sampler classification or coverage could not be verified"}
    elif sample_meta["provided"]:
        sp = sample_agg["players"][pid]
        idle_s, active_s = sp[f"{prefix}_idle_samples"], sp[f"{prefix}_active_samples"]
        blocked_s, inside_s = sp[f"{prefix}_blocked_samples"], sp[f"{prefix}_inside_samples"]
        if sample_meta["complete_tick_coverage"]:
            idle_duration = {
                "status": "sampled_every_tick", "requires_external_sampling": False,
                "idle_unit_samples": idle_s, "active_unit_samples": active_s,
                "blocked_unit_samples": blocked_s, "inside_unit_samples": inside_s,
                "idle_unit_seconds": _num(idle_s / world.hz),
                "active_unit_seconds": _num(active_s / world.hz),
                "blocked_unit_seconds": _num(blocked_s / world.hz),
            }
        else:
            idle_duration = {
                "status": "sampled_periodic", "requires_external_sampling": False,
                "idle_unit_samples": idle_s, "active_unit_samples": active_s,
                "blocked_unit_samples": blocked_s, "inside_unit_samples": inside_s,
                "idle_unit_seconds": None,
                "reason": "periodic external samples observe sampled ticks only; between-sample transitions are unobserved",
            }
    else:
        idle_duration = {
            "status": "unknown", "requires_external_sampling": True,
            "ticks": None, "seconds": None, "reason": _RAM_IDLE_REASON,
        }

    if not trace_ok:
        return {
            "trace_available": False, "total": None,
            "with_enemy_building_damage": None, "without_enemy_building_damage": None,
            "by_activity_status": None, "ordered_without_building_damage": None,
            "never_ordered_without_building_damage": None,
            "rejected_only_without_building_damage": None, "damaged_other_only": None,
            "enemy_building_damage": None, "friendly_building_damage": None,
            "enemy_non_building_damage": None, "friendly_non_building_damage": None,
            "by_building_kind": None, "by_building_category": None,
            "enemy_buildings_killed_direct": None, "friendly_buildings_killed_direct": None,
            "end_snapshot": end_snapshot, "idle_duration": idle_duration, "units": None,
        }

    enemy_b, friendly_b, enemy_nb, friendly_nb = _new_dmg(), _new_dmg(), _new_dmg(), _new_dmg()
    by_bkind, by_bcat = defaultdict(_new_dmg), defaultdict(_new_dmg)
    enemy_b_kills = friendly_b_kills = 0
    status_counts: Counter[str] = Counter()
    units_out = []
    umap = sample_agg["units_ram" if ram_only else "units_siege"]

    for uid in sorted(unit_ids):
        tr = siege_trackers[uid]
        status = _siege_activity_status(tr)
        status_counts[status] += 1
        _merge_dmg(enemy_b, tr["enemy_building_damage"])
        _merge_dmg(friendly_b, tr["friendly_building_damage"])
        _merge_dmg(enemy_nb, tr["enemy_non_building_damage"])
        _merge_dmg(friendly_nb, tr["friendly_non_building_damage"])
        _merge_dmg_map(by_bkind, tr["by_building_kind"])
        _merge_dmg_map(by_bcat, tr["by_building_category"])
        enemy_b_kills += tr["enemy_buildings_killed_direct"]
        friendly_b_kills += tr["friendly_buildings_killed_direct"]

        live = world.units.get(uid)
        row = {
            "id": uid, "spawn_kind": tr["spawn_kind"], "final_kind": tr["final_kind"],
            "spawn_tick": tr["spawn_tick"], "death_tick": tr["death_tick"],
            "death_reason": tr["death_reason"], "removed_tick": tr["removed_tick"],
            "alive_at_end": live is not None,
            "end_order_verb": live.order.verb if live is not None else None,
            "end_blocked_ticks": live.blocked if live is not None else None,
            "end_inside": bool(live.inside) if live is not None else None,
            "dealt_enemy_building_damage": tr["enemy_building_damage"]["actual"] > 0,
            "dealt_any_building_damage": (tr["enemy_building_damage"]["actual"] + tr["friendly_building_damage"]["actual"]) > 0,
            "ordered": tr["accepted_non_idle_orders"] > 0,
            "activity_status": status,
            "accepted_orders": tr["accepted_orders"],
            "accepted_non_idle_orders": tr["accepted_non_idle_orders"],
            "accepted_by_verb": dict(sorted(tr["accepted_by_verb"].items())),
            "attack_building_orders": tr["attack_building_orders"],
            "attack_enemy_building_orders": tr["attack_enemy_building_orders"],
            "attack_unit_orders": tr["attack_unit_orders"],
            "attack_unknown_target_orders": tr["attack_unknown_target_orders"],
            "rejected_orders": tr["rejected_orders"],
            "rejected_by_reason": dict(sorted(tr["rejected_by_reason"].items())),
            "start_events": tr["start_events"], "arrive_events": tr["arrive_events"],
            "blocked_events": tr["blocked_events"], "sidestep_events": tr["sidestep_events"],
            "boarded_events": tr["boarded_events"], "unloaded_events": tr["unloaded_events"],
            "fire_events": tr["fire_events"], "fire_at_building_events": tr["fire_at_building_events"],
            "fire_at_enemy_building_events": tr["fire_at_enemy_building_events"],
            "miss_events": tr["miss_events"], "miss_on_vanished_target_events": tr["miss_on_vanished_target_events"],
            "enemy_building_damage": _fin_dmg(tr["enemy_building_damage"]),
            "friendly_building_damage": _fin_dmg(tr["friendly_building_damage"]),
            "enemy_non_building_damage": _fin_dmg(tr["enemy_non_building_damage"]),
            "friendly_non_building_damage": _fin_dmg(tr["friendly_non_building_damage"]),
            "by_building_kind": _fin_dmg_map(tr["by_building_kind"]),
            "by_building_category": _fin_dmg_map(tr["by_building_category"]),
            "enemy_buildings_killed_direct": tr["enemy_buildings_killed_direct"],
            "friendly_buildings_killed_direct": tr["friendly_buildings_killed_direct"],
            "first_enemy_building_damage_tick": tr["first_enemy_building_damage_tick"],
            "last_enemy_building_damage_tick": tr["last_enemy_building_damage_tick"],
        }
        if sample_meta["provided"]:
            u_s = umap.get(uid, {"samples": 0, "idle": 0, "active": 0, "blocked": 0, "inside": 0})
            row["sampled_activity"] = {
                "samples": u_s["samples"], "idle_samples": u_s["idle"], "active_samples": u_s["active"],
                "blocked_samples": u_s["blocked"], "inside_samples": u_s["inside"],
            }
            if uncertain and (evidence == "unknown" or uid not in umap):
                row["sampled_activity"] = dict.fromkeys(row["sampled_activity"])
                row["sampled_activity"]["status"] = "unknown"
            elif uncertain:
                row["sampled_activity"]["status"] = "unbound_observations"
        units_out.append(row)

    with_dmg = status_counts["damaged_enemy_building"]
    total = len(unit_ids)
    return {
        "trace_available": True, "total": total,
        "with_enemy_building_damage": with_dmg, "without_enemy_building_damage": total - with_dmg,
        "by_activity_status": dict(sorted(status_counts.items())),
        "ordered_without_building_damage": status_counts["ordered_no_damage"] + status_counts["ordered_and_fired_no_damage"],
        "never_ordered_without_building_damage": status_counts["never_ordered_no_damage"] + status_counts["fired_no_damage"],
        "rejected_only_without_building_damage": status_counts["rejected_only_no_damage"],
        "damaged_other_only": status_counts["damaged_other_only"],
        "enemy_building_damage": _fin_dmg(enemy_b), "friendly_building_damage": _fin_dmg(friendly_b),
        "enemy_non_building_damage": _fin_dmg(enemy_nb), "friendly_non_building_damage": _fin_dmg(friendly_nb),
        "by_building_kind": _fin_dmg_map(by_bkind), "by_building_category": _fin_dmg_map(by_bcat),
        "enemy_buildings_killed_direct": enemy_b_kills, "friendly_buildings_killed_direct": friendly_b_kills,
        "end_snapshot": end_snapshot, "idle_duration": idle_duration, "units": units_out,
    }


def _category_dmg_summary(by_cat: dict[str, dict]) -> dict:
    cats = {cat: _fin_dmg(by_cat[cat]) for cat in TARGET_CATEGORIES}
    if "unknown" in by_cat and by_cat["unknown"]["hits"]:
        cats["unknown"] = _fin_dmg(by_cat["unknown"])
    workers_all, buildings_all, non_mil = _new_dmg(), _new_dmg(), _new_dmg()
    for cat in WORKER_CATEGORIES:
        _merge_dmg(workers_all, by_cat[cat])
    for cat in BUILDING_CATEGORIES:
        _merge_dmg(buildings_all, by_cat[cat])
    for cat in NON_MILITARY_BUILDING_CATEGORIES:
        _merge_dmg(non_mil, by_cat[cat])
    return {
        "by_category": cats,
        "workers_all": _fin_dmg(workers_all),
        "buildings_all": _fin_dmg(buildings_all),
        "non_military_buildings": _fin_dmg(non_mil),
    }


def _raid_shares(total_actual: float, by_cat: dict[str, dict]) -> dict[str, float | None]:
    workers = sum(by_cat[c]["actual"] for c in WORKER_CATEGORIES)
    buildings = sum(by_cat[c]["actual"] for c in BUILDING_CATEGORIES)
    non_mil = sum(by_cat[c]["actual"] for c in NON_MILITARY_BUILDING_CATEGORIES)
    return {
        "villager": _ratio(by_cat["villager"]["actual"], total_actual),
        "workers_all": _ratio(workers, total_actual),
        "military_unit": _ratio(by_cat["military_unit"]["actual"], total_actual),
        "military_production_building": _ratio(by_cat["military_production_building"]["actual"], total_actual),
        "worker_production_building": _ratio(by_cat["worker_production_building"]["actual"], total_actual),
        "other_production_building": _ratio(by_cat["other_production_building"]["actual"], total_actual),
        "non_production_building": _ratio(by_cat["non_production_building"]["actual"], total_actual),
        "non_military_buildings": _ratio(non_mil, total_actual),
        "buildings_all": _ratio(buildings, total_actual),
    }


def _exposure_section(world: World, pids: Sequence[int], sample_meta: dict, sample_agg: dict, *, detail: bool) -> dict:
    if world.tick == 0 and not sample_meta["provided"]:
        return {"status": "zero_duration", "requires_external_sampling": False, "reason": "match has not advanced past tick 0"}
    if not sample_meta["provided"]:
        return {"status": "unknown", "requires_external_sampling": True, "reason": _EXPOSURE_REASON}

    unit_samples = sum(sample_agg["players"][p]["unit_samples_in_enemy_building_range"] for p in pids)
    distinct_units = sum(len(sample_agg["players"][p]["distinct_units_in_enemy_building_range"]) for p in pids)
    pursuing_samples = sum(sample_agg["players"][p]["pursuing_worker_samples"] for p in pids)
    pursuing_units = sum(len(sample_agg["players"][p]["pursuing_worker_units"]) for p in pids)
    out = {
        "status": "sampled_every_tick" if sample_meta["complete_tick_coverage"] else "sampled_periodic",
        "requires_external_sampling": False,
        "unit_samples_in_enemy_building_range": unit_samples,
        "distinct_units_in_enemy_building_range": distinct_units,
        "unit_seconds_in_enemy_building_range": (
            _num(unit_samples / world.hz) if sample_meta["complete_tick_coverage"] else None
        ),
        "unit_samples_pursuing_worker_in_enemy_building_range": pursuing_samples,
        "distinct_units_pursuing_worker_in_enemy_building_range": pursuing_units,
    }
    if detail:
        sp = sample_agg["players"][pids[0]]
        out["by_threatening_building_kind"] = {
            bk: {"unit_samples": sp["by_bkind_samples"][bk], "distinct_units": len(sp["by_bkind_units"][bk])}
            for bk in sorted(sp["by_bkind_samples"])
        }
        out["by_exposed_unit_kind"] = dict(sorted(sp["by_vkind_samples"].items()))
    return out


def _format_trace_metrics(pr: dict, *, include_player_maps: bool) -> dict:
    bf_dealt_dmg = {
        "total": _fin_dmg(pr["bf_dealt_total"]),
        "enemy": _fin_dmg(pr["bf_dealt_enemy"]),
        "friendly_fire": _fin_dmg(pr["bf_dealt_friendly"]),
        "direct": _fin_dmg(pr["bf_dealt_direct"]),
        "splash": _fin_dmg(pr["bf_dealt_splash"]),
        "by_building_kind": _fin_dmg_map(pr["bf_dealt_by_bkind"]),
        "enemy_by_building_kind": _fin_dmg_map(pr["bf_dealt_enemy_by_bkind"]),
        "by_victim_category": _fin_dmg_map(pr["bf_dealt_by_vcat"]),
        "by_victim_kind": _fin_dmg_map(pr["bf_dealt_by_vkind"]),
    }
    bf_dealt_kills = {
        "direct_enemy": pr["bf_kills_direct_enemy"],
        "direct_friendly": pr["bf_kills_direct_friendly"],
        "direct_sole_building": pr["bf_kills_direct_sole"],
        "direct_multi_building": pr["bf_kills_direct_multi_building"],
        "direct_multi_source": pr["bf_kills_direct_multi_source"],
        "assisted_enemy": len(pr["bf_kills_assisted_enemy_victims"]),
        "assisted_friendly": len(pr["bf_kills_assisted_friendly_victims"]),
        "carrier_lost_enemy": pr["bf_kills_carrier_lost_enemy"],
        "carrier_lost_friendly": pr["bf_kills_carrier_lost_friendly"],
        "direct_by_building_kind": dict(sorted(pr["bf_kills_direct_by_bkind"].items())),
        "direct_by_victim_category": dict(sorted(pr["bf_kills_direct_by_vcat"].items())),
        "direct_by_victim_kind": dict(sorted(pr["bf_kills_direct_by_vkind"].items())),
    }
    bf_taken_dmg = {
        "total": _fin_dmg(pr["bf_taken_total"]),
        "from_enemy": _fin_dmg(pr["bf_taken_from_enemy"]),
        "from_friendly": _fin_dmg(pr["bf_taken_from_friendly"]),
        "from_unknown": _fin_dmg(pr["bf_taken_from_unknown"]),
        "direct": _fin_dmg(pr["bf_taken_direct"]),
        "splash": _fin_dmg(pr["bf_taken_splash"]),
        "by_building_kind": _fin_dmg_map(pr["bf_taken_by_bkind"]),
        "from_enemy_by_building_kind": _fin_dmg_map(pr["bf_taken_from_enemy_by_bkind"]),
        "by_victim_category": _fin_dmg_map(pr["bf_taken_by_vcat"]),
        "by_victim_kind": _fin_dmg_map(pr["bf_taken_by_vkind"]),
    }
    bf_taken_deaths = {
        "direct_by_enemy_building": pr["bf_deaths_direct_enemy"],
        "direct_by_friendly_building": pr["bf_deaths_direct_friendly"],
        "direct_sole_building": pr["bf_deaths_direct_sole"],
        "direct_multi_building": pr["bf_deaths_direct_multi_building"],
        "direct_multi_source": pr["bf_deaths_direct_multi_source"],
        "assisted_by_enemy_building": pr["bf_deaths_assisted_enemy"],
        "assisted_by_friendly_building": pr["bf_deaths_assisted_friendly"],
        "with_any_enemy_building_damage": pr["bf_deaths_direct_enemy"] + pr["bf_deaths_assisted_enemy"],
        "carrier_lost_to_enemy_building": pr["bf_deaths_carrier_lost_enemy"],
        "carrier_lost_to_friendly_building": pr["bf_deaths_carrier_lost_friendly"],
        "direct_by_building_kind": dict(sorted(pr["bf_deaths_direct_by_bkind"].items())),
        "direct_by_victim_category": dict(sorted(pr["bf_deaths_direct_by_vcat"].items())),
        "direct_by_victim_kind": dict(sorted(pr["bf_deaths_direct_by_vkind"].items())),
        "direct_enemy_with_active_attack_worker_order": pr["bf_deaths_enemy_active_attack_worker"],
        "direct_enemy_with_active_attack_worker_order_by_victim_kind": dict(
            sorted(pr["bf_deaths_enemy_active_attack_worker_by_vkind"].items())
        ),
    }

    raid_dealt_en = {
        "total": _fin_dmg(pr["raid_dealt_enemy_total"]),
        "direct": _fin_dmg(pr["raid_dealt_enemy_direct"]),
        "splash": _fin_dmg(pr["raid_dealt_enemy_splash"]),
        **_category_dmg_summary(pr["raid_dealt_enemy_by_cat"]),
        "by_kind": _fin_dmg_map(pr["raid_dealt_enemy_by_kind"]),
        "kills_by_category": {cat: pr["raid_kills_enemy_by_cat"].get(cat, 0) for cat in TARGET_CATEGORIES},
        "kills_by_kind": dict(sorted(pr["raid_kills_enemy_by_kind"].items())),
        "carrier_lost_by_category": dict(sorted(pr["raid_carrier_lost_enemy_by_cat"].items())),
    }
    raid_dealt_ff = {
        "total": _fin_dmg(pr["raid_dealt_friendly_total"]),
        "splash": _fin_dmg(pr["raid_dealt_friendly_splash"]),
        "by_category": _fin_dmg_map(pr["raid_dealt_friendly_by_cat"]),
        "by_kind": _fin_dmg_map(pr["raid_dealt_friendly_by_kind"]),
        "kills_by_category": dict(sorted(pr["raid_kills_friendly_by_cat"].items())),
        "kills_by_kind": dict(sorted(pr["raid_kills_friendly_by_kind"].items())),
        "carrier_lost_by_category": dict(sorted(pr["raid_carrier_lost_friendly_by_cat"].items())),
    }
    raid_taken_en = {
        "total": _fin_dmg(pr["raid_taken_enemy_total"]),
        "direct": _fin_dmg(pr["raid_taken_enemy_direct"]),
        "splash": _fin_dmg(pr["raid_taken_enemy_splash"]),
        **_category_dmg_summary(pr["raid_taken_enemy_by_cat"]),
        "by_kind": _fin_dmg_map(pr["raid_taken_enemy_by_kind"]),
        "deaths_by_category": {cat: pr["raid_deaths_enemy_by_cat"].get(cat, 0) for cat in TARGET_CATEGORIES},
        "deaths_by_kind": dict(sorted(pr["raid_deaths_enemy_by_kind"].items())),
        "carrier_lost_by_category": dict(sorted(pr["raid_carrier_lost_taken_enemy_by_cat"].items())),
    }
    raid_taken_ff = {
        "total": _fin_dmg(pr["raid_taken_friendly_total"]),
        "splash": _fin_dmg(pr["raid_taken_friendly_splash"]),
        "by_category": _fin_dmg_map(pr["raid_taken_friendly_by_cat"]),
        "by_kind": _fin_dmg_map(pr["raid_taken_friendly_by_kind"]),
        "deaths_by_category": dict(sorted(pr["raid_deaths_friendly_by_cat"].items())),
        "deaths_by_kind": dict(sorted(pr["raid_deaths_friendly_by_kind"].items())),
        "carrier_lost_by_category": dict(sorted(pr["raid_carrier_lost_taken_friendly_by_cat"].items())),
    }

    if include_player_maps:
        bf_dealt_dmg["by_victim_player"] = _fin_dmg_map(pr["bf_dealt_by_vplayer"])
        bf_dealt_kills["direct_by_victim_player"] = dict(sorted(pr["bf_kills_direct_by_vplayer"].items()))
        bf_taken_dmg["by_attacker_player"] = _fin_dmg_map(pr["bf_taken_by_aplayer"])
        bf_taken_deaths["direct_by_attacker_player"] = dict(sorted(pr["bf_deaths_direct_by_aplayer"].items()))
        raid_dealt_en["by_attacker_kind"] = _fin_dmg_map(pr["raid_dealt_enemy_by_akind"])
        raid_dealt_en["by_victim_player"] = _fin_dmg_map(pr["raid_dealt_enemy_by_vplayer"])
        raid_taken_en["by_attacker_kind"] = _fin_dmg_map(pr["raid_taken_enemy_by_akind"])
        raid_taken_en["by_attacker_player"] = _fin_dmg_map(pr["raid_taken_enemy_by_aplayer"])

    return {
        "building_fire_dealt": {"damage": bf_dealt_dmg, "kills": bf_dealt_kills},
        "building_fire_taken": {"damage": bf_taken_dmg, "deaths": bf_taken_deaths},
        "raid_damage_dealt": {
            "enemy": raid_dealt_en,
            "friendly_fire": raid_dealt_ff,
            "shares": _raid_shares(pr["raid_dealt_enemy_total"]["actual"], pr["raid_dealt_enemy_by_cat"]),
        },
        "raid_damage_taken": {"from_enemy": raid_taken_en, "from_friendly": raid_taken_ff},
        "death_attribution": {
            "total": pr["deaths_total"],
            "by_attribution": dict(sorted(pr["deaths_by_attribution"].items())),
        },
    }


def _merge_player_states(members: Sequence[int], states: dict[int, dict]) -> dict:
    """Merge per-seat replay states into a team-level state, deduplicating assisted victims."""
    acc = _new_player_state()
    for pid in members:
        src = states[pid]
        for key, val in src.items():
            if isinstance(val, int):
                acc[key] += val
            elif isinstance(val, set):
                acc[key].update(val)
            elif isinstance(val, Counter):
                acc[key].update(val)
            elif isinstance(val, defaultdict):
                _merge_dmg_map(acc[key], val)
            elif isinstance(val, dict) and "hits" in val:
                _merge_dmg(acc[key], val)
    return acc


def _build_player(
    world: World,
    pid: int,
    living_units: list,
    ram_kinds: frozenset[str],
    replayed: dict | None,
    sample_meta: dict,
    sample_agg: dict,
) -> dict:
    p = world.players[pid]
    trace_ok = replayed is not None
    if trace_ok:
        pr = replayed["players"][pid]
        core = _format_trace_metrics(pr, include_player_maps=True)
        vanished_misses = {"miss_total": pr["miss_total"], "miss_on_vanished_target": pr["miss_on_vanished_target"]}
        recovery_signals = {
            "heal_events_received": pr["heal_events_received"],
            "repair_events_received": pr["repair_events_received"],
        }
    else:
        w_loss = sum(n for (o, _), n in world.losses.items() if o == pid and n)
        core = {
            "building_fire_dealt": None, "building_fire_taken": None,
            "raid_damage_dealt": None, "raid_damage_taken": None,
            "death_attribution": {"total": w_loss, "by_attribution": None},
        }
        vanished_misses = None
        recovery_signals = None

    return {
        "id": pid, "team": p.slot.team, "side": _side_key(p.slot), "civ": p.slot.civ,
        "defeated": bool(p.defeated),
        **core,
        "rams": _build_siege_section(
            world, pid, replayed["ram_ids_by_owner"][pid] if trace_ok else [],
            replayed["siege_trackers"] if trace_ok else {}, living_units, ram_kinds,
            sample_meta, sample_agg, ram_only=True, trace_ok=trace_ok,
        ),
        "siege": _build_siege_section(
            world, pid, replayed["siege_ids_by_owner"][pid] if trace_ok else [],
            replayed["siege_trackers"] if trace_ok else {}, living_units, ram_kinds,
            sample_meta, sample_agg, ram_only=False, trace_ok=trace_ok,
        ),
        "vanished_target_misses": vanished_misses,
        "recovery_signals": recovery_signals,
        "exposure_and_pursuit": _exposure_section(world, (pid,), sample_meta, sample_agg, detail=True),
    }


def _build_team(
    world: World,
    side_id: int,
    team_id: int | None,
    members: list[int],
    players_out: dict[str, dict],
    replayed: dict | None,
    sample_meta: dict,
    sample_agg: dict,
) -> dict:
    trace_ok = replayed is not None
    rows = [players_out[str(pid)] for pid in members]
    end_snap = {
        k: sum(r["rams"]["end_snapshot"][k] for r in rows)
        for k in ("alive", "end_idle", "end_blocked", "end_inside")
    }

    if trace_ok:
        merged = _merge_player_states(members, replayed["players"])
        core = _format_trace_metrics(merged, include_player_maps=False)
        ram_en_b, ram_ff_b, ram_en_nb, ram_ff_nb = _new_dmg(), _new_dmg(), _new_dmg(), _new_dmg()
        ram_by_bkind, ram_by_bcat = defaultdict(_new_dmg), defaultdict(_new_dmg)
        ram_status: Counter[str] = Counter()
        for pid in members:
            for uid in replayed["ram_ids_by_owner"][pid]:
                tr = replayed["siege_trackers"][uid]
                ram_status[_siege_activity_status(tr)] += 1
                _merge_dmg(ram_en_b, tr["enemy_building_damage"])
                _merge_dmg(ram_ff_b, tr["friendly_building_damage"])
                _merge_dmg(ram_en_nb, tr["enemy_non_building_damage"])
                _merge_dmg(ram_ff_nb, tr["friendly_non_building_damage"])
                _merge_dmg_map(ram_by_bkind, tr["by_building_kind"])
                _merge_dmg_map(ram_by_bcat, tr["by_building_category"])
        total_rams = sum(r["rams"]["total"] for r in rows)
        with_dmg = ram_status["damaged_enemy_building"]
        team_rams = {
            "trace_available": True, "total": total_rams,
            "with_enemy_building_damage": with_dmg, "without_enemy_building_damage": total_rams - with_dmg,
            "by_activity_status": dict(sorted(ram_status.items())),
            "ordered_without_building_damage": ram_status["ordered_no_damage"] + ram_status["ordered_and_fired_no_damage"],
            "never_ordered_without_building_damage": ram_status["never_ordered_no_damage"] + ram_status["fired_no_damage"],
            "rejected_only_without_building_damage": ram_status["rejected_only_no_damage"],
            "damaged_other_only": ram_status["damaged_other_only"],
            "enemy_building_damage": _fin_dmg(ram_en_b), "friendly_building_damage": _fin_dmg(ram_ff_b),
            "enemy_non_building_damage": _fin_dmg(ram_en_nb), "friendly_non_building_damage": _fin_dmg(ram_ff_nb),
            "by_building_kind": _fin_dmg_map(ram_by_bkind), "by_building_category": _fin_dmg_map(ram_by_bcat),
            "enemy_buildings_killed_direct": sum(r["rams"]["enemy_buildings_killed_direct"] for r in rows),
            "end_snapshot": end_snap,
        }
    else:
        core = {
            "building_fire_dealt": None, "building_fire_taken": None,
            "raid_damage_dealt": None, "raid_damage_taken": None,
            "death_attribution": {"total": sum(r["death_attribution"]["total"] for r in rows), "by_attribution": None},
        }
        team_rams = {
            "trace_available": False, "total": None,
            "with_enemy_building_damage": None, "without_enemy_building_damage": None,
            "by_activity_status": None, "ordered_without_building_damage": None,
            "never_ordered_without_building_damage": None,
            "rejected_only_without_building_damage": None, "damaged_other_only": None,
            "enemy_building_damage": None, "friendly_building_damage": None,
            "enemy_non_building_damage": None, "friendly_non_building_damage": None,
            "by_building_kind": None, "by_building_category": None,
            "enemy_buildings_killed_direct": None, "end_snapshot": end_snap,
        }

    return {
        "side": side_id, "team": team_id, "players": members,
        **core,
        "rams": team_rams,
        "exposure_and_pursuit": _exposure_section(world, members, sample_meta, sample_agg, detail=False),
    }


def summarize(world: World, *, partial: bool = False, samples=None, catalog=None) -> dict:
    """Return a read-only JSON-serializable raid and building-fire breakdown for ``world``.

    Raises ``ValueError`` when tracing is disabled or ``world.events`` is
    truncated/mismatched with ``world.counts``, unless ``partial=True`` is
    passed. In partial mode, trace-dependent fields are ``None`` rather than ``0``.

    Optional ``samples`` accepts a ``RaidSampler`` instance, ``sampler.export()``,
    or a sequence of sample dicts collected externally during the run. Without
    external sampling, trajectory/exposure and continuous idle duration metrics
    remain explicitly ``unknown`` and are never inferred from end-state distances.
    """
    if not isinstance(world, World):
        raise TypeError(f"expected a World instance, got {type(world).__name__}")

    trace_info = _check_trace(world)
    trace_ok = trace_info["complete"]
    if not trace_ok and not partial:
        raise ValueError(
            f"incomplete event trace ({trace_info['status']}): "
            f"recorded {trace_info['recorded_events']} of {trace_info['expected_events']} events; "
            "enable trace=True without clearing events or pass partial=True"
        )

    if catalog is None and isinstance(samples, RaidSampler):
        catalog = samples.catalog
    sample_meta, sample_rows = _normalize_samples(world, samples, trace_ok=trace_ok, catalog=catalog)

    errors: list[dict] = []
    unknowns: list[dict] = []
    if not trace_ok:
        unknowns.append({"kind": "event_trace", "status": trace_info["status"], "reason": _PARTIAL_TRACE_REASON})
    if world.tick > 0 and not sample_meta["provided"]:
        unknowns.append({"kind": "exposure_and_pursuit", "requires_external_sampling": True, "reason": _EXPOSURE_REASON})
        unknowns.append({"kind": "ram_idle_duration", "requires_external_sampling": True, "reason": _RAM_IDLE_REASON})

    classify, global_roles, seat_roles = _build_classifier(world)
    ram_kinds, unresolved = _ram_identity(world, catalog)
    replayed = _replay_trace(world, classify, ram_kinds, errors, unknowns) if trace_ok else None
    if replayed is not None:
        _check_sample_units(sample_rows, replayed["registry"])
    _classify_sampled_rams(world, sample_meta, sample_rows, ram_kinds,
                           None if replayed is None else replayed["registry"])
    binding = sample_meta["binding"]
    if binding is not None and binding["status"] != "verified":
        unknowns.append({"kind": "sample_binding", "status": binding["status"],
                         "unverified": binding["unverified"], "reason": _BINDING_REASON})
    sample_agg = _aggregate_samples(world, sample_meta, sample_rows)

    player_ids = sorted(world.players)
    own_units: dict[int, list] = {pid: [] for pid in player_ids}
    for unit in world.units.values():
        if unit.owner in own_units:
            own_units[unit.owner].append(unit)
        else:
            errors.append({"code": "unit_unknown_owner", "detail": f"living unit {unit.id} has unknown owner {unit.owner}"})

    players_out = {
        str(pid): _build_player(world, pid, own_units[pid], ram_kinds, replayed, sample_meta, sample_agg)
        for pid in player_ids
    }

    side_members: dict[str, list[int]] = defaultdict(list)
    side_meta: dict[str, tuple[tuple[int, int], int, int | None]] = {}
    for pid in player_ids:
        slot = world.players[pid].slot
        sk = _side_key(slot)
        side_members[sk].append(pid)
        side_meta[sk] = ((0, slot.team) if slot.team is not None else (1, slot.id), slot.side, slot.team)

    teams_out = {
        sk: _build_team(world, side_id, team_id, side_members[sk], players_out, replayed, sample_meta, sample_agg)
        for sk, (_, side_id, team_id) in sorted(side_meta.items(), key=lambda kv: kv[1][0])
    }

    if unresolved:
        affected = defaultdict(set)
        for pid, actors in own_units.items():
            affected[pid].update(u.kind for u in actors if u.kind in unresolved)
        if replayed is not None:
            for entry in replayed["registry"].values():
                affected[entry["owner"]].update(entry["kinds_seen"] & unresolved)
        for pid in player_ids:
            if affected[pid]:
                row = players_out[str(pid)]
                row["rams"] = _unknown_ram_section(row["rams"], affected[pid])
                unknowns.append(dict(kind="ram_identity", seat=pid, types=sorted(affected[pid])))
        for side, members in side_members.items():
            missing = set().union(*(affected[p] for p in members))
            if missing:
                team = teams_out[side]
                team["rams"] = _unknown_ram_section(team["rams"], missing)
    seat_overrides = {
        str(pid): {k: v for k, v in sorted(roles.items()) if global_roles.get(k) != v}
        for pid, roles in sorted(seat_roles.items())
    }
    seat_overrides = {k: v for k, v in seat_overrides.items() if v}

    outcome = world.outcome or {"status": "running", "winners": []}
    return {
        "schema": SCHEMA,
        "match": {
            "tick": world.tick, "time": _num(world.time), "hz": world.hz, "seed": world.seed,
            "victory": world.victory, "status": outcome["status"], "winners": list(outcome["winners"]),
            "rules": {"label": world.rules.label, "fingerprint": world.rules.fingerprint},
        },
        "trace": trace_info,
        "sampling": sample_meta,
        "classification": {
            "categories": list(TARGET_CATEGORIES),
            "by_kind": dict(sorted(global_roles.items())),
            "seat_overrides": seat_overrides,
        },
        "errors": errors,
        "unknowns": unknowns,
        "unknown_source_damage": _fin_dmg(replayed["unknown_source_damage"]) if trace_ok else None,
        "unknown_target_damage": _fin_dmg(replayed["unknown_target_damage"]) if trace_ok else None,
        "players": players_out,
        "teams": teams_out,
    }


__all__ = [
    "BUILDING_CATEGORIES",
    "NON_MILITARY_BUILDING_CATEGORIES",
    "RaidSampler",
    "SAMPLE_SCHEMA",
    "SCHEMA",
    "TARGET_CATEGORIES",
    "WORKER_CATEGORIES",
    "summarize",
]
