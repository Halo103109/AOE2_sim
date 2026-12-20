"""Offline map objectives: control sites, contested capture, relic transport and loss.

Standalone, deterministic, standard-library-only module designed to pair with
``sim.World``, ``sim.combat``, and ``sim.economy`` without modifying ``w.outcome``.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from math import floor, hypot

from . import combat
from .model import Order, Point
from .rules import RESOURCES, integer, number

SCHEMA = "sim.objectives.v1"
STATE_SCHEMA = "sim.objectives.state.v1"
OBJECTIVE_VERBS = frozenset(("take_relic", "store_relic", "drop_relic"))
_SCALE = 1_000_000
_ZERO_RATE = (0.0, 0.0, 0.0, 0.0)


def _point(value, label="pos") -> Point:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{label} must be a 2-element coordinate")
    x, y = value
    return float(number(x)), float(number(y))


def _positive_number(value, label="value") -> float:
    val = float(number(value))
    if val <= 0.0:
        raise ValueError(f"{label} must be > 0, got {value!r}")
    return val


def _boolean(value, label="flag") -> bool:
    if type(value) is not bool:
        raise ValueError(f"{label} must be boolean, got {value!r}")
    return value


def _name_tuple(value, label="names") -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be a list of non-empty names")
    out = []
    seen = set()
    for item in value:
        if not isinstance(item, str) or not item:
            raise ValueError(f"{label} entries must be non-empty strings")
        if item in seen:
            raise ValueError(f"duplicate entry {item!r} in {label}")
        seen.add(item)
        out.append(item)
    return tuple(out)


def _rate_vector(value, label="income") -> tuple[float, float, float, float]:
    if value is None:
        return _ZERO_RATE
    if isinstance(value, dict):
        unknown = set(value) - set(RESOURCES)
        if unknown:
            raise ValueError(f"unknown resource in {label}: {sorted(unknown)}")
        seq = [value.get(k, 0.0) for k in RESOURCES]
    elif isinstance(value, (list, tuple)) and len(value) == len(RESOURCES):
        seq = list(value)
    else:
        raise ValueError(f"{label} must be a 4-resource vector or mapping")
    return tuple(float(number(v)) for v in seq)


@dataclass(frozen=True, slots=True)
class SiteSpec:
    id: int
    pos: Point
    radius: float
    capture_s: float
    decap_s: float
    income: tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class RelicSpec:
    id: int
    pos: Point


@dataclass(frozen=True, slots=True)
class SiteView:
    """Read-only per-seat view of a control site."""
    id: int
    pos: Point
    radius: float
    visible: bool
    owner_side: int | None
    capturing_side: int | None
    progress_ticks: int
    capture_ticks: int
    contested: bool
    status: str
    tick: int


@dataclass(frozen=True, slots=True)
class RelicView:
    """Read-only per-seat view of a visible or remembered relic."""
    id: int
    state: str
    pos: Point
    carrier: int
    depository: int
    owner: int
    tick: int


@dataclass(frozen=True, slots=True)
class ObjectiveView:
    """Immutable per-seat objective observation. Never exposes unseen entities."""
    tick: int
    owner: int
    side: int
    sites: tuple[SiteView, ...]
    relics: tuple[RelicView, ...]
    relic_memory: tuple[RelicView, ...]
    own_carried: tuple[tuple[int, int], ...]
    own_stored: tuple[tuple[int, tuple[int, ...]], ...]


@dataclass(slots=True)
class _SiteState:
    id: int
    pos: Point
    radius: float
    capture_s: float
    decap_s: float
    income: tuple[float, float, float, float]
    owner_side: int | None = None
    capturing_side: int | None = None
    progress_ticks: int = 0
    contested: bool = False
    disrupted: bool = False
    status: str = "neutral"


@dataclass(slots=True)
class _RelicState:
    id: int
    pos: Point
    state: str = "ground"   # "ground", "carried", "stored"
    carrier: int = 0
    depository: int = 0
    owner: int = 0


def _seen(w, owner: int, point: Point) -> bool:
    """Match World._refresh visibility exactly (including foundation sight=2)."""
    px, py = point
    for u in w.units.values():
        if u.owner != owner or u.inside:
            continue
        sight = w.spec(u).sight if not u.builders_needed else 2.0
        dx, dy = px - u.x, py - u.y
        if dx * dx + dy * dy <= sight * sight:
            return True
    return False


def _site_distance(u, spec, site_pos: Point) -> float:
    dx, dy = abs(u.x - site_pos[0]), abs(u.y - site_pos[1])
    half = spec.footprint / 2.0
    return hypot(max(0.0, dx - half), max(0.0, dy - half))


def _find_drop_pos(w, pos: Point, owner: int, avoid: set[tuple[int, int]]) -> Point:
    """Find a deterministic open land cell near pos for dropping a relic."""
    if (w.grid.contains(pos) and w.grid.allows(pos, "land")
            and (floor(pos[0]), floor(pos[1])) not in avoid):
        return (float(pos[0]), float(pos[1]))
    facing = w.players[owner].slot.facing or 1 if owner in w.players else 1
    max_r = hypot(w.grid.width, w.grid.height) + 1.0
    for use_avoid in (True, False):
        blocked = avoid if use_avoid else frozenset()
        for r in (1.5, 3.0, 6.0, 12.0, max_r):
            cells = w.grid.around(pos, r, "land", blocked, facing)
            if cells:
                return (float(cells[0][0]), float(cells[0][1]))
    return (float(pos[0]), float(pos[1]))


class Objectives:
    """Configurable offline map-objective tracker for control sites and relics."""

    def __init__(self, config: dict):
        if not isinstance(config, dict):
            raise ValueError("objectives config must be a dict")
        allowed_top = {"schema", "sites", "site_rules", "relics", "relic_rules"}
        unknown = set(config) - allowed_top
        if unknown:
            raise ValueError(f"unknown objectives config keys: {sorted(unknown)}")
        if "schema" in config and config["schema"] != SCHEMA:
            raise ValueError(f"expected schema {SCHEMA!r}, got {config['schema']!r}")

        site_rules = config.get("site_rules", {})
        if not isinstance(site_rules, dict):
            raise ValueError("site_rules must be a dict")
        unknown_sr = set(site_rules) - {
            "radius", "capture_s", "decap_s", "required", "hold_s",
            "contest_mode", "loss_mode", "require_presence",
            "allow_buildings", "unit_kinds", "income",
        }
        if unknown_sr:
            raise ValueError(f"unknown site_rules keys: {sorted(unknown_sr)}")

        default_radius = _positive_number(site_rules.get("radius", 3.0), "site_rules.radius")
        default_capture_s = float(number(site_rules.get("capture_s", 5.0)))
        default_decap_s = (float(number(site_rules["decap_s"]))
                           if "decap_s" in site_rules else default_capture_s)
        default_site_income = _rate_vector(site_rules.get("income"), "site_rules.income")
        self.site_contest_mode = site_rules.get("contest_mode", "pause")
        if self.site_contest_mode not in ("pause", "reset"):
            raise ValueError("site_rules.contest_mode must be 'pause' or 'reset'")
        self.site_loss_mode = site_rules.get("loss_mode", "reset")
        if self.site_loss_mode not in ("reset", "pause"):
            raise ValueError("site_rules.loss_mode must be 'reset' or 'pause'")
        self.site_require_presence = _boolean(
            site_rules.get("require_presence", False), "site_rules.require_presence"
        )
        self.site_allow_buildings = _boolean(
            site_rules.get("allow_buildings", False), "site_rules.allow_buildings"
        )
        self.site_unit_kinds = _name_tuple(
            site_rules.get("unit_kinds", ()), "site_rules.unit_kinds"
        )
        self.site_hold_s = (None if site_rules.get("hold_s") is None
                            else float(number(site_rules["hold_s"])))

        raw_sites = config.get("sites", [])
        if not isinstance(raw_sites, (list, tuple)):
            raise ValueError("sites must be a list of dicts")
        site_specs: list[SiteSpec] = []
        seen_site_ids: set[int] = set()
        for row in raw_sites:
            if not isinstance(row, dict):
                raise ValueError("each site entry must be a dict")
            unknown_s = set(row) - {"id", "pos", "radius", "capture_s", "decap_s", "income"}
            if unknown_s:
                raise ValueError(f"unknown site keys: {sorted(unknown_s)}")
            if "id" not in row or "pos" not in row:
                raise ValueError("site requires 'id' and 'pos'")
            sid = integer(row["id"], 1)
            if sid in seen_site_ids:
                raise ValueError(f"duplicate site id {sid}")
            seen_site_ids.add(sid)
            pos = _point(row["pos"], f"site[{sid}].pos")
            radius = _positive_number(row.get("radius", default_radius), f"site[{sid}].radius")
            cap_s = float(number(row.get("capture_s", default_capture_s)))
            decap_s = (float(number(row["decap_s"])) if "decap_s" in row
                       else (cap_s if "capture_s" in row else default_decap_s))
            inc = (_rate_vector(row["income"], f"site[{sid}].income")
                   if "income" in row else default_site_income)
            site_specs.append(SiteSpec(sid, pos, radius, cap_s, decap_s, inc))
        site_specs.sort(key=lambda s: s.id)
        self.site_specs = tuple(site_specs)

        if "required" in site_rules and site_rules["required"] is not None:
            req = integer(site_rules["required"], 1)
            if req > len(self.site_specs):
                raise ValueError("site_rules.required exceeds number of sites")
            self.sites_required: int | None = req
        else:
            self.sites_required = len(self.site_specs) if self.site_specs else None

        relic_rules = config.get("relic_rules", {})
        if not isinstance(relic_rules, dict):
            raise ValueError("relic_rules must be a dict")
        unknown_rr = set(relic_rules) - {
            "carriers", "depositories", "capacity", "pickup_reach",
            "store_reach", "pickup_tie", "required", "hold_s",
            "loss_mode", "income",
        }
        if unknown_rr:
            raise ValueError(f"unknown relic_rules keys: {sorted(unknown_rr)}")

        self.carriers = _name_tuple(relic_rules.get("carriers", ()), "relic_rules.carriers")
        self.depositories = _name_tuple(
            relic_rules.get("depositories", ()), "relic_rules.depositories"
        )
        cap = relic_rules.get("capacity")
        self.depository_capacity = None if cap is None else integer(cap, 1)
        self.pickup_reach = _positive_number(
            relic_rules.get("pickup_reach", 0.9), "relic_rules.pickup_reach"
        )
        self.store_reach = _positive_number(
            relic_rules.get("store_reach", 0.9), "relic_rules.store_reach"
        )
        self.pickup_tie = relic_rules.get("pickup_tie", "id")
        if self.pickup_tie not in ("id", "rng", "contest"):
            raise ValueError("relic_rules.pickup_tie must be 'id', 'rng' or 'contest'")
        self.relic_hold_s = (None if relic_rules.get("hold_s") is None
                             else float(number(relic_rules["hold_s"])))
        self.relic_loss_mode = relic_rules.get("loss_mode", "reset")
        if self.relic_loss_mode not in ("reset", "pause"):
            raise ValueError("relic_rules.loss_mode must be 'reset' or 'pause'")
        self.relic_income = _rate_vector(relic_rules.get("income"), "relic_rules.income")

        raw_relics = config.get("relics", [])
        if not isinstance(raw_relics, (list, tuple)):
            raise ValueError("relics must be a list of dicts")
        relic_specs: list[RelicSpec] = []
        seen_relic_ids: set[int] = set()
        for row in raw_relics:
            if not isinstance(row, dict):
                raise ValueError("each relic entry must be a dict")
            unknown_r = set(row) - {"id", "pos"}
            if unknown_r:
                raise ValueError(f"unknown relic keys: {sorted(unknown_r)}")
            if "id" not in row or "pos" not in row:
                raise ValueError("relic requires 'id' and 'pos'")
            rid = integer(row["id"], 1)
            if rid in seen_relic_ids:
                raise ValueError(f"duplicate relic id {rid}")
            seen_relic_ids.add(rid)
            relic_specs.append(RelicSpec(rid, _point(row["pos"], f"relic[{rid}].pos")))
        relic_specs.sort(key=lambda r: r.id)
        self.relic_specs = tuple(relic_specs)

        if self.relic_specs and (not self.carriers or not self.depositories):
            raise ValueError("relics require non-empty relic_rules.carriers and depositories")
        if "required" in relic_rules and relic_rules["required"] is not None:
            rreq = integer(relic_rules["required"], 1)
            if rreq > len(self.relic_specs):
                raise ValueError("relic_rules.required exceeds number of relics")
            self.relics_required: int | None = rreq
        else:
            self.relics_required = len(self.relic_specs) if self.relic_specs else None

        # Canonical immutable config copy (caller dict mutations cannot affect us)
        self._config = {
            "schema": SCHEMA,
            "sites": [
                {
                    "id": s.id,
                    "pos": [s.pos[0], s.pos[1]],
                    "radius": s.radius,
                    "capture_s": s.capture_s,
                    "decap_s": s.decap_s,
                    "income": list(s.income),
                }
                for s in self.site_specs
            ],
            "site_rules": {
                "radius": default_radius,
                "capture_s": default_capture_s,
                "decap_s": default_decap_s,
                "required": self.sites_required,
                "hold_s": self.site_hold_s,
                "contest_mode": self.site_contest_mode,
                "loss_mode": self.site_loss_mode,
                "require_presence": self.site_require_presence,
                "allow_buildings": self.site_allow_buildings,
                "unit_kinds": list(self.site_unit_kinds),
                "income": list(default_site_income),
            },
            "relics": [
                {"id": r.id, "pos": [r.pos[0], r.pos[1]]}
                for r in self.relic_specs
            ],
            "relic_rules": {
                "carriers": list(self.carriers),
                "depositories": list(self.depositories),
                "capacity": self.depository_capacity,
                "pickup_reach": self.pickup_reach,
                "store_reach": self.store_reach,
                "pickup_tie": self.pickup_tie,
                "required": self.relics_required,
                "hold_s": self.relic_hold_s,
                "loss_mode": self.relic_loss_mode,
                "income": list(self.relic_income),
            },
        }

        # Runtime state (pure JSON-friendly primitives / slotted dataclasses)
        self._last_tick = 0
        self._sites: dict[int, _SiteState] = {
            s.id: _SiteState(s.id, s.pos, s.radius, s.capture_s, s.decap_s, s.income)
            for s in self.site_specs
        }
        self._relics: dict[int, _RelicState] = {
            r.id: _RelicState(r.id, r.pos)
            for r in self.relic_specs
        }
        self._carrier_relic: dict[int, int] = {}
        self._site_hold_ticks: dict[int, int] = {}
        self._relic_hold_ticks: dict[int, int] = {}
        self._income_acc: dict[int, list[int]] = {}
        self._site_memory: dict[int, dict[int, dict]] = {}
        self._relic_memory: dict[int, dict[int, dict]] = {}
        self._aim: dict[int, Point] = {}
        self._syncing = False

    def validate(self, w) -> None:
        """Verify config compatibility with a World's rules and map bounds/terrain."""
        types = w.rules.types
        for kind in self.site_unit_kinds:
            if kind not in types:
                raise ValueError(f"unknown site unit kind {kind!r} in world rules")
        for kind in self.carriers:
            spec = types.get(kind)
            if spec is None or spec.footprint:
                raise ValueError(f"invalid relic carrier kind {kind!r}")
        for kind in self.depositories:
            spec = types.get(kind)
            if spec is None or not spec.footprint:
                raise ValueError(f"invalid relic depository kind {kind!r}")
        for s in self.site_specs:
            if not w.grid.contains(s.pos):
                raise ValueError(f"site {s.id} position {s.pos} outside grid")
        for r in self.relic_specs:
            if not w.grid.contains(r.pos):
                raise ValueError(f"relic {r.id} position {r.pos} outside grid")
            if w.grid.rows[floor(r.pos[1])][floor(r.pos[0])] != ".":
                raise ValueError(f"relic {r.id} position {r.pos} must be on land terrain")

    def _ensure_valid(self, w) -> None:
        self.validate(w)

    def _capture_ticks(self, w, seconds: float) -> int:
        return 0 if seconds == 0.0 else w.ticks(seconds)

    def _sync_sight(self, w, owner: int) -> None:
        """Update per-seat fog-of-war memories using World's current sight."""
        w._refresh()
        p = w.players[owner]
        s_mem = self._site_memory.setdefault(owner, {})
        for sid, site in self._sites.items():
            if _seen(w, owner, site.pos):
                s_mem[sid] = {
                    "owner_side": site.owner_side,
                    "capturing_side": site.capturing_side,
                    "progress_ticks": site.progress_ticks,
                    "capture_ticks": self._capture_ticks(
                        w, site.decap_s if site.owner_side is not None else site.capture_s
                    ),
                    "contested": site.contested,
                    "status": site.status,
                    "tick": w.tick,
                }

        r_mem = self._relic_memory.setdefault(owner, {})
        visible_now: set[int] = set()
        for rid, r in self._relics.items():
            row = self._visible_relic_row(w, owner, p, r)
            if row is not None:
                visible_now.add(rid)
                r_mem[rid] = row

        for rid in tuple(r_mem):
            if rid in visible_now:
                continue
            remembered = r_mem[rid]
            mem_pos = (remembered["pos"][0], remembered["pos"][1])
            if _seen(w, owner, mem_pos):
                del r_mem[rid]

    def _visible_relic_row(self, w, owner: int, p, r: _RelicState) -> dict | None:
        if r.state == "ground":
            if _seen(w, owner, r.pos):
                return {
                    "id": r.id,
                    "state": "ground",
                    "pos": [r.pos[0], r.pos[1]],
                    "carrier": 0,
                    "depository": 0,
                    "owner": 0,
                    "tick": w.tick,
                }
            return None
        if r.state == "carried":
            carrier = w.units.get(r.carrier)
            if carrier is None:
                return None
            if carrier.owner == owner:
                pos = carrier.pos
                if carrier.inside and carrier.inside in w.units:
                    pos = w.units[carrier.inside].pos
                return {
                    "id": r.id,
                    "state": "carried",
                    "pos": [pos[0], pos[1]],
                    "carrier": carrier.id,
                    "depository": 0,
                    "owner": owner,
                    "tick": w.tick,
                }
            if carrier.id in p.visible:
                return {
                    "id": r.id,
                    "state": "carried",
                    "pos": [carrier.x, carrier.y],
                    "carrier": p.handles[carrier.id],
                    "depository": 0,
                    "owner": carrier.owner,
                    "tick": w.tick,
                }
            return None
        # stored
        dep = w.units.get(r.depository)
        if dep is None:
            return None
        if dep.owner == owner:
            return {
                "id": r.id,
                "state": "stored",
                "pos": [dep.x, dep.y],
                "carrier": 0,
                "depository": dep.id,
                "owner": owner,
                "tick": w.tick,
            }
        if dep.id in p.visible:
            return {
                "id": r.id,
                "state": "stored",
                "pos": [dep.x, dep.y],
                "carrier": 0,
                "depository": p.handles[dep.id],
                "owner": dep.owner,
                "tick": w.tick,
            }
        return None

    def observe(self, w, owner: int) -> ObjectiveView:
        """Return a strictly read-only, fog-of-war-safe view for one seat."""
        self._ensure_valid(w)
        p = w.players[owner]
        self._sync_sight(w, owner)

        s_mem = self._site_memory.get(owner, {})
        site_views = []
        for sid in sorted(self._sites):
            site = self._sites[sid]
            vis = _seen(w, owner, site.pos)
            if vis:
                cap_ticks = self._capture_ticks(
                    w, site.decap_s if site.owner_side is not None else site.capture_s
                )
                site_views.append(SiteView(
                    id=site.id,
                    pos=site.pos,
                    radius=site.radius,
                    visible=True,
                    owner_side=site.owner_side,
                    capturing_side=site.capturing_side,
                    progress_ticks=site.progress_ticks,
                    capture_ticks=cap_ticks,
                    contested=site.contested,
                    status=site.status,
                    tick=w.tick,
                ))
            elif sid in s_mem:
                mem = s_mem[sid]
                site_views.append(SiteView(
                    id=site.id,
                    pos=site.pos,
                    radius=site.radius,
                    visible=False,
                    owner_side=mem["owner_side"],
                    capturing_side=mem["capturing_side"],
                    progress_ticks=mem["progress_ticks"],
                    capture_ticks=mem["capture_ticks"],
                    contested=mem["contested"],
                    status=mem["status"],
                    tick=mem["tick"],
                ))
            else:
                site_views.append(SiteView(
                    id=site.id,
                    pos=site.pos,
                    radius=site.radius,
                    visible=False,
                    owner_side=None,
                    capturing_side=None,
                    progress_ticks=0,
                    capture_ticks=self._capture_ticks(w, site.capture_s),
                    contested=False,
                    status="unknown",
                    tick=-1,
                ))

        visible_relics: list[RelicView] = []
        visible_ids: set[int] = set()
        own_carried: list[tuple[int, int]] = []
        own_stored_map: dict[int, list[int]] = {}

        for rid in sorted(self._relics):
            r = self._relics[rid]
            row = self._visible_relic_row(w, owner, p, r)
            if row is not None:
                visible_ids.add(rid)
                visible_relics.append(RelicView(
                    id=row["id"],
                    state=row["state"],
                    pos=(row["pos"][0], row["pos"][1]),
                    carrier=row["carrier"],
                    depository=row["depository"],
                    owner=row["owner"],
                    tick=row["tick"],
                ))
            if r.state == "carried" and r.owner == owner and r.carrier in w.units:
                own_carried.append((r.carrier, rid))
            elif r.state == "stored" and r.owner == owner and r.depository in w.units:
                own_stored_map.setdefault(r.depository, []).append(rid)

        relic_memory: list[RelicView] = []
        for rid, mem in sorted(self._relic_memory.get(owner, {}).items()):
            if rid in visible_ids:
                continue
            relic_memory.append(RelicView(
                id=mem["id"],
                state=mem["state"],
                pos=(mem["pos"][0], mem["pos"][1]),
                carrier=mem["carrier"],
                depository=mem["depository"],
                owner=mem["owner"],
                tick=mem["tick"],
            ))

        own_carried.sort()
        own_stored = tuple((dep_id, tuple(sorted(rids)))
                           for dep_id, rids in sorted(own_stored_map.items()))
        return ObjectiveView(
            tick=w.tick,
            owner=owner,
            side=p.slot.side,
            sites=tuple(site_views),
            relics=tuple(visible_relics),
            relic_memory=tuple(relic_memory),
            own_carried=tuple(own_carried),
            own_stored=own_stored,
        )

    def command(self, w, u, order: Order) -> str:
        """Validate and install an objective order; return '' or rejection reason."""
        self._ensure_valid(w)
        if not isinstance(order, Order):
            raise TypeError("expected Order")
        if (u is None or u.id not in w.units or u.id != order.actor
                or u.owner not in w.players or u.inside or u.builders_needed
                or w.players[u.owner].defeated):
            return "unavailable"
        verb = order.verb
        if verb not in OBJECTIVE_VERBS:
            return "unknown"

        if verb == "take_relic":
            if u.kind not in self.carriers:
                return "not_a_carrier"
            if u.id in self._carrier_relic:
                return "already_carrying"
            rid = order.target
            if type(rid) is not int or rid <= 0:
                return "unknown_relic"
            self._sync_sight(w, u.owner)
            r = self._relics.get(rid)
            p = w.players[u.owner]
            # Check visible state first, then per-seat memory. Never leak unseen relics.
            vis = self._visible_relic_row(w, u.owner, p, r) if r is not None else None
            if vis is not None:
                if vis["state"] != "ground":
                    return "relic_unavailable"
                aim = (vis["pos"][0], vis["pos"][1])
            else:
                mem = self._relic_memory.get(u.owner, {}).get(rid)
                if mem is None:
                    return "unknown_relic"
                if mem["state"] != "ground":
                    return "relic_unavailable"
                aim = (mem["pos"][0], mem["pos"][1])
            if not w.spec(u).speed and hypot(u.x - aim[0], u.y - aim[1]) > self.pickup_reach + 1e-8:
                return "immobile"
            if u.order != order:
                u.assign(order)
            self._aim[u.id] = aim
            return ""

        if verb == "store_relic":
            if u.id not in self._carrier_relic:
                return "no_relic"
            tid = order.target
            if type(tid) is not int or tid <= 0:
                return "invalid_depository"
            dep = w.units.get(tid)
            if (dep is None or dep.owner != u.owner or dep.inside
                    or dep.builders_needed or dep.kind not in self.depositories):
                return "invalid_depository"
            if self.depository_capacity is not None:
                stored = sum(1 for r in self._relics.values()
                             if r.state == "stored" and r.depository == dep.id)
                if stored >= self.depository_capacity:
                    return "depository_full"
            if (not w.spec(u).speed
                    and combat.separation(u, dep, w.spec(u), w.spec(dep)) > self.store_reach + 1e-8):
                return "immobile"
            if u.order != order:
                u.assign(order)
            self._aim.pop(u.id, None)
            return ""

        # drop_relic
        if u.id not in self._carrier_relic:
            return "no_relic"
        if order.point is not None:
            if not w.grid.contains(order.point):
                return "invalid_destination"
            pt = (float(order.point[0]), float(order.point[1]))
            if not w.spec(u).speed and hypot(u.x - pt[0], u.y - pt[1]) > self.pickup_reach + 1e-8:
                return "immobile"
            order = Order(order.actor, order.verb, order.target, pt, order.item)
        if u.order != order:
            u.assign(order)
        self._aim.pop(u.id, None)
        return ""

    def plan(self, w, u, moves: dict) -> None:
        """Plan real movement for objective orders using w.grid and combat.travel."""
        self._ensure_valid(w)
        if u.inside or u.builders_needed or w.players[u.owner].defeated:
            return
        verb = u.order.verb
        if verb == "take_relic":
            if u.id in self._carrier_relic:
                self._aim.pop(u.id, None)
                u.assign(Order(u.id, "idle"))
                return
            rid = u.order.target
            r = self._relics.get(rid)
            self._sync_sight(w, u.owner)
            p = w.players[u.owner]
            vis = self._visible_relic_row(w, u.owner, p, r) if r is not None else None
            if vis is not None:
                if vis["state"] != "ground":
                    self._aim.pop(u.id, None)
                    u.assign(Order(u.id, "idle"))
                    return
                goal = (vis["pos"][0], vis["pos"][1])
                self._aim[u.id] = goal
            else:
                mem = self._relic_memory.get(u.owner, {}).get(rid)
                if mem is None or mem["state"] != "ground":
                    self._aim.pop(u.id, None)
                    u.assign(Order(u.id, "idle"))
                    return
                goal = (mem["pos"][0], mem["pos"][1])
                self._aim[u.id] = goal
            if hypot(u.x - goal[0], u.y - goal[1]) > self.pickup_reach + 1e-8:
                stop = min(self.pickup_reach * 0.85, max(0.0, self.pickup_reach - 0.05))
                combat.travel(w, u, goal, stop, moves)
            return

        if verb == "store_relic":
            if u.id not in self._carrier_relic:
                u.assign(Order(u.id, "idle"))
                return
            dep = w.units.get(u.order.target)
            if (dep is None or dep.owner != u.owner or dep.inside
                    or dep.builders_needed or dep.kind not in self.depositories):
                u.assign(Order(u.id, "idle"))
                return
            spec, dspec = w.spec(u), w.spec(dep)
            if combat.separation(u, dep, spec, dspec) > self.store_reach + 1e-8:
                margin = min(self.store_reach * 0.85, max(0.0, self.store_reach - 0.05))
                stop = (margin
                        + (0.0 if spec.footprint else spec.radius)
                        + (dspec.footprint / 2.0 if dspec.footprint else dspec.radius))
                combat.travel(w, u, dep.pos, stop, moves)
            return

        if verb == "drop_relic":
            if u.id not in self._carrier_relic:
                u.assign(Order(u.id, "idle"))
                return
            if u.order.point is not None:
                px, py = u.order.point
                if hypot(u.x - px, u.y - py) > self.pickup_reach + 1e-8:
                    stop = min(self.pickup_reach * 0.85, max(0.0, self.pickup_reach - 0.05))
                    combat.travel(w, u, (px, py), stop, moves)

    def _record_owner_drop_memory(self, w, owner: int, rid: int, u_pos: Point, drop_pos: Point, sight: float) -> None:
        r_mem = self._relic_memory.setdefault(owner, {})
        if hypot(drop_pos[0] - u_pos[0], drop_pos[1] - u_pos[1]) <= sight + 1e-8:
            r_mem[rid] = {
                "id": rid,
                "state": "ground",
                "pos": [drop_pos[0], drop_pos[1]],
                "carrier": 0,
                "depository": 0,
                "owner": 0,
                "tick": w.tick,
            }
        else:
            r_mem.pop(rid, None)

    def on_death(self, w, u, source: int = 0) -> None:
        """Drop any relic(s) held by a fallen carrier or destroyed depository."""
        self._ensure_valid(w)
        self._aim.pop(u.id, None)
        avoid: set[tuple[int, int]] = set()
        sight = (w.spec(u).sight if not u.builders_needed else 2.0) if u.owner in w.players else 2.0
        # Carrier death
        rid = self._carrier_relic.pop(u.id, None)
        if rid is not None:
            r = self._relics[rid]
            pos = _find_drop_pos(w, u.pos, u.owner, avoid)
            avoid.add((floor(pos[0]), floor(pos[1])))
            r.state = "ground"
            r.pos = pos
            r.carrier = 0
            r.depository = 0
            r.owner = 0
            if u.owner in w.players:
                self._record_owner_drop_memory(w, u.owner, rid, u.pos, pos, sight)
            w.event("relic_dropped", u.id, owner=u.owner, relic=rid,
                    pos=pos, reason="carrier_died", source=source)

        # Depository destruction
        stored_ids = sorted(
            r.id for r in self._relics.values()
            if r.state == "stored" and r.depository == u.id
        )
        for srid in stored_ids:
            r = self._relics[srid]
            pos = _find_drop_pos(w, u.pos, u.owner, avoid)
            avoid.add((floor(pos[0]), floor(pos[1])))
            r.state = "ground"
            r.pos = pos
            r.carrier = 0
            r.depository = 0
            r.owner = 0
            if u.owner in w.players:
                self._record_owner_drop_memory(w, u.owner, srid, u.pos, pos, sight)
            w.event("relic_dropped", u.id, owner=u.owner, relic=srid,
                    pos=pos, reason="depository_destroyed", source=source)

    def _drop_orphaned_relics(self, w) -> None:
        """Safety cleanup if any holder vanished outside on_death."""
        avoid: set[tuple[int, int]] = set()
        for r in self._relics.values():
            if r.state == "carried" and r.carrier not in w.units:
                self._carrier_relic.pop(r.carrier, None)
                pos = _find_drop_pos(w, r.pos, r.owner, avoid)
                avoid.add((floor(pos[0]), floor(pos[1])))
                old_carrier, old_owner = r.carrier, r.owner
                r.state = "ground"
                r.pos = pos
                r.carrier = 0
                r.depository = 0
                r.owner = 0
                if old_owner in w.players:
                    self._relic_memory.get(old_owner, {}).pop(r.id, None)
                w.event("relic_dropped", old_carrier, owner=old_owner, relic=r.id,
                        pos=pos, reason="carrier_lost", source=0)
            elif r.state == "stored" and r.depository not in w.units:
                pos = _find_drop_pos(w, r.pos, r.owner, avoid)
                avoid.add((floor(pos[0]), floor(pos[1])))
                old_dep, old_owner = r.depository, r.owner
                r.state = "ground"
                r.pos = pos
                r.carrier = 0
                r.depository = 0
                r.owner = 0
                if old_owner in w.players:
                    self._relic_memory.get(old_owner, {}).pop(r.id, None)
                w.event("relic_dropped", old_dep, owner=old_owner, relic=r.id,
                        pos=pos, reason="depository_lost", source=0)
        for uid in tuple(self._aim):
            if uid not in w.units:
                del self._aim[uid]

    def _credit_income(self, w, owner: int, rate: tuple[float, float, float, float]) -> None:
        if not any(rate):
            return
        p = w.players.get(owner)
        if p is None or p.defeated:
            return
        acc = self._income_acc.setdefault(owner, [0, 0, 0, 0])
        denom = w.hz * _SCALE
        delta = [0, 0, 0, 0]
        for i, per_s in enumerate(rate):
            if per_s:
                acc[i] += round(per_s * _SCALE)
                whole = acc[i] // denom
                if whole:
                    acc[i] -= whole * denom
                    delta[i] = whole
        if any(delta):
            for i, amt in enumerate(delta):
                p.stock[i] += amt
            p.log_cost("objective_in", tuple(delta))
            w.event("objective_income", 0, owner=owner, amount=tuple(delta))

    def _resolve_relic_actions(self, w) -> set[int]:
        """Resolve drops, stores, and contested pickups after movement/combat.

        Returns the set of relic IDs that were newly stored on this tick.
        """
        newly_stored: set[int] = set()

        # Sync carried relic positions to current carrier (or host transport) positions
        for r in self._relics.values():
            if r.state == "carried":
                u = w.units[r.carrier]
                if u.inside and u.inside in w.units:
                    r.pos = w.units[u.inside].pos
                else:
                    r.pos = u.pos

        # 1. Resolve drop_relic orders
        avoid: set[tuple[int, int]] = set()
        for uid in sorted(w.units):
            u = w.units[uid]
            if (u.inside or u.builders_needed or w.players[u.owner].defeated
                    or u.order.verb != "drop_relic"):
                continue
            rid = self._carrier_relic.get(uid)
            if rid is None:
                u.assign(Order(u.id, "idle"))
                continue
            dest = u.order.point
            if dest is not None and hypot(u.x - dest[0], u.y - dest[1]) > self.pickup_reach + 1e-8:
                continue
            target_pos = dest if dest is not None else u.pos
            drop_pos = _find_drop_pos(w, target_pos, u.owner, avoid)
            avoid.add((floor(drop_pos[0]), floor(drop_pos[1])))
            del self._carrier_relic[uid]
            r = self._relics[rid]
            r.state = "ground"
            r.pos = drop_pos
            r.carrier = 0
            r.depository = 0
            r.owner = 0
            u.assign(Order(u.id, "idle"))
            w.event("relic_dropped", u.id, owner=u.owner, relic=rid,
                    pos=drop_pos, reason="ordered", source=u.id)

        # 2. Resolve store_relic orders (deterministic closest then lowest unit id)
        store_candidates: list[tuple[float, int, object, object]] = []
        for u in w.units.values():
            if (u.inside or u.builders_needed or w.players[u.owner].defeated
                    or u.order.verb != "store_relic"):
                continue
            if u.id not in self._carrier_relic:
                u.assign(Order(u.id, "idle"))
                continue
            dep = w.units.get(u.order.target)
            if (dep is None or dep.owner != u.owner or dep.inside
                    or dep.builders_needed or dep.kind not in self.depositories):
                u.assign(Order(u.id, "idle"))
                continue
            sep = combat.separation(u, dep, w.spec(u), w.spec(dep))
            if sep <= self.store_reach + 1e-8:
                store_candidates.append((round(sep, 9), u.id, u, dep))
        store_candidates.sort(key=lambda item: (item[0], item[1]))
        stored_counts: dict[int, int] = {}
        for r in self._relics.values():
            if r.state == "stored":
                stored_counts[r.depository] = stored_counts.get(r.depository, 0) + 1
        for _, _, u, dep in store_candidates:
            rid = self._carrier_relic.get(u.id)
            if rid is None:
                continue
            if (self.depository_capacity is not None
                    and stored_counts.get(dep.id, 0) >= self.depository_capacity):
                w.event("relic_depository_full", u.id, owner=u.owner, target=dep.id, relic=rid)
                u.assign(Order(u.id, "idle"))
                continue
            del self._carrier_relic[u.id]
            r = self._relics[rid]
            r.state = "stored"
            r.pos = dep.pos
            r.carrier = 0
            r.depository = dep.id
            r.owner = dep.owner
            stored_counts[dep.id] = stored_counts.get(dep.id, 0) + 1
            newly_stored.add(rid)
            u.assign(Order(u.id, "idle"))
            w.event("relic_stored", u.id, owner=u.owner, relic=rid, target=dep.id, pos=dep.pos)

        # 3. Resolve take_relic orders (simultaneous contention per relic)
        contenders_by_relic: dict[int, list[tuple[float, int, object]]] = {}
        for u in w.units.values():
            if (u.inside or u.builders_needed or w.players[u.owner].defeated
                    or u.order.verb != "take_relic"):
                continue
            if u.id in self._carrier_relic or u.kind not in self.carriers:
                self._aim.pop(u.id, None)
                u.assign(Order(u.id, "idle"))
                continue
            rid = u.order.target
            r = self._relics.get(rid)
            if r is None:
                self._aim.pop(u.id, None)
                u.assign(Order(u.id, "idle"))
                continue
            if r.state == "ground":
                dist = hypot(u.x - r.pos[0], u.y - r.pos[1])
                if dist <= self.pickup_reach + 1e-8:
                    contenders_by_relic.setdefault(rid, []).append((round(dist, 9), u.id, u))
            else:
                # If carrier reached its believed aim spot and relic isn't on the ground, stop.
                aim = self._aim.get(u.id)
                if aim is not None and hypot(u.x - aim[0], u.y - aim[1]) <= self.pickup_reach + 1e-8:
                    self._aim.pop(u.id, None)
                    u.assign(Order(u.id, "idle"))

        for rid in sorted(contenders_by_relic):
            contenders = sorted(contenders_by_relic[rid], key=lambda item: (item[0], item[1]))
            best_dist = contenders[0][0]
            tied = [item for item in contenders if item[0] == best_dist]
            if len(tied) > 1 and self.pickup_tie == "contest":
                sides = {w.players[item[2].owner].slot.side for item in tied}
                if len(sides) > 1:
                    w.event("relic_contested", 0, relic=rid,
                            contenders=tuple(item[1] for item in tied))
                    continue
            if len(tied) > 1 and self.pickup_tie == "rng":
                winner = w.rng(f"objective:pickup:{rid}").choice(tied)[2]
            else:
                winner = tied[0][2]

            r = self._relics[rid]
            r.state = "carried"
            r.carrier = winner.id
            r.depository = 0
            r.owner = winner.owner
            r.pos = winner.pos
            self._carrier_relic[winner.id] = rid
            self._aim.pop(winner.id, None)
            winner.assign(Order(winner.id, "idle"))
            w.event("relic_taken", winner.id, owner=winner.owner, relic=rid, pos=winner.pos)

            for _, uid, loser in contenders:
                if uid != winner.id:
                    self._aim.pop(uid, None)
                    loser.assign(Order(loser.id, "idle"))

        return newly_stored

    def _update_sites(self, w) -> tuple[set[int], set[int]]:
        """Advance control site capture/contest state.

        Returns (just_captured_with_work_site_ids, present_owner_site_ids).
        """
        just_captured_with_work: set[int] = set()
        present_owner_sites: set[int] = set()
        active_sides = {
            p.slot.side for p in w.players.values() if not p.defeated
        }

        for sid in sorted(self._sites):
            site = self._sites[sid]
            cap_ticks = self._capture_ticks(w, site.capture_s)
            decap_ticks = self._capture_ticks(w, site.decap_s)

            # Clear ownership if controlling side is completely defeated
            if site.owner_side is not None and site.owner_side not in active_sides:
                site.owner_side = None
                site.capturing_side = None
                site.progress_ticks = 0

            present_sides: set[int] = set()
            for u in w.units.values():
                if u.inside or u.builders_needed or w.players[u.owner].defeated:
                    continue
                spec = w.spec(u)
                if spec.footprint and not self.site_allow_buildings:
                    continue
                if self.site_unit_kinds and u.kind not in self.site_unit_kinds:
                    continue
                if _site_distance(u, spec, site.pos) <= site.radius + 1e-8:
                    present_sides.add(w.players[u.owner].slot.side)

            prev_owner = site.owner_side
            if len(present_sides) >= 2:
                site.contested = True
                site.disrupted = True
                if site.owner_side is None and self.site_contest_mode == "reset":
                    site.capturing_side = None
                    site.progress_ticks = 0
                site.status = "contested"
            elif len(present_sides) == 1:
                sole = next(iter(present_sides))
                site.contested = False
                if site.owner_side is None:
                    site.disrupted = False
                    if cap_ticks == 0:
                        site.owner_side = sole
                        site.capturing_side = None
                        site.progress_ticks = decap_ticks
                        site.status = "controlled"
                    else:
                        if site.capturing_side != sole:
                            site.capturing_side = sole
                            site.progress_ticks = 1
                        else:
                            site.progress_ticks += 1
                        if site.progress_ticks >= cap_ticks:
                            site.owner_side = sole
                            site.capturing_side = None
                            site.progress_ticks = decap_ticks
                            site.status = "controlled"
                            just_captured_with_work.add(sid)
                        else:
                            site.status = "capturing"
                elif site.owner_side == sole:
                    site.disrupted = False
                    site.capturing_side = None
                    if site.progress_ticks < decap_ticks:
                        site.progress_ticks = min(decap_ticks, site.progress_ticks + 1)
                    site.status = "controlled"
                else:
                    # Enemy alone neutralizing owned site
                    site.disrupted = True
                    if decap_ticks == 0:
                        site.owner_side = None
                        site.capturing_side = None
                        site.progress_ticks = 0
                        if cap_ticks == 0:
                            site.owner_side = sole
                            site.progress_ticks = 0
                            site.status = "controlled"
                        else:
                            site.status = "neutral"
                    else:
                        site.progress_ticks = max(0, site.progress_ticks - 1)
                        if site.progress_ticks == 0:
                            site.owner_side = None
                            site.capturing_side = None
                            site.status = "neutral"
                        else:
                            site.status = "contested"
            else:
                site.contested = False
                site.disrupted = False
                if site.owner_side is None:
                    if site.progress_ticks > 0 and self.site_contest_mode == "reset":
                        site.capturing_side = None
                        site.progress_ticks = 0
                    site.status = "capturing" if site.progress_ticks > 0 else "neutral"
                else:
                    site.status = "controlled"

            if site.owner_side is not None and site.owner_side in present_sides:
                present_owner_sites.add(sid)

            if site.owner_side != prev_owner:
                if site.owner_side is None:
                    w.event("site_neutralized", 0, site=sid, prev_side=prev_owner, pos=site.pos)
                else:
                    w.event("site_captured", 0, site=sid, side=site.owner_side,
                            prev_side=prev_owner, pos=site.pos)

        return just_captured_with_work, present_owner_sites

    def finish(self, w) -> set[int]:
        """Update sites, relic actions, timers, passive income; return winning sides.

        Never modifies ``w.outcome``.
        """
        self._ensure_valid(w)
        if self._last_tick and w.tick <= self._last_tick:
            # A second call would count hold time and pay income twice for one tick.
            raise ValueError("objectives finish() runs once per tick, after the world steps")
        self._last_tick = w.tick

        # Cleanup any holders removed without on_death
        self._drop_orphaned_relics(w)

        # 1. Resolve relic drops, deliveries, and pickups
        newly_stored = self._resolve_relic_actions(w)

        # 2. Update control sites
        just_captured_with_work, present_owner_sites = self._update_sites(w)

        # 3. Collect all sides to evaluate
        active_players_by_side: dict[int, list[int]] = {}
        for owner, p in sorted(w.players.items()):
            if not p.defeated:
                active_players_by_side.setdefault(p.slot.side, []).append(owner)
        all_sides = sorted(
            set(active_players_by_side)
            | set(self._site_hold_ticks)
            | set(self._relic_hold_ticks)
        )

        winners: set[int] = set()

        # 4. Evaluate site passive income & site hold timers
        if self._sites:
            for site in self._sites.values():
                if (site.owner_side is not None and not site.disrupted
                        and site.id not in just_captured_with_work
                        and (not self.site_require_presence or site.id in present_owner_sites)):
                    for owner in active_players_by_side.get(site.owner_side, ()):
                        self._credit_income(w, owner, site.income)

            if self.sites_required is not None:
                req = self.sites_required
                hold_target = (None if self.site_hold_s is None
                               else self._capture_ticks(w, self.site_hold_s))
                for side in all_sides:
                    if side not in active_players_by_side:
                        self._site_hold_ticks[side] = 0
                        continue
                    owned = [
                        s for s in self._sites.values()
                        if s.owner_side == side
                        and (not self.site_require_presence or s.id in present_owner_sites)
                    ]
                    if len(owned) < req:
                        if self.site_loss_mode == "reset":
                            self._site_hold_ticks[side] = 0
                        continue
                    clean = [s for s in owned if not s.disrupted]
                    if len(clean) < req:
                        if self.site_contest_mode == "reset":
                            self._site_hold_ticks[side] = 0
                        continue
                    ready = [s for s in clean if s.id not in just_captured_with_work]
                    if len(ready) >= req:
                        self._site_hold_ticks[side] = self._site_hold_ticks.get(side, 0) + 1
                    else:
                        self._site_hold_ticks.setdefault(side, 0)
                    if hold_target is not None and self._site_hold_ticks[side] >= hold_target:
                        winners.add(side)

        # 5. Evaluate relic passive income & relic hold timers
        if self._relics:
            stored_by_side: dict[int, int] = {}
            ready_stored_by_side: dict[int, int] = {}
            for r in self._relics.values():
                if r.state != "stored":
                    continue
                p = w.players.get(r.owner)
                if p is None or p.defeated:
                    continue
                side = p.slot.side
                stored_by_side[side] = stored_by_side.get(side, 0) + 1
                if r.id not in newly_stored:
                    ready_stored_by_side[side] = ready_stored_by_side.get(side, 0) + 1
                    self._credit_income(w, r.owner, self.relic_income)

            if self.relics_required is not None:
                rreq = self.relics_required
                rhold_target = (None if self.relic_hold_s is None
                                else self._capture_ticks(w, self.relic_hold_s))
                for side in all_sides:
                    if side not in active_players_by_side:
                        self._relic_hold_ticks[side] = 0
                        continue
                    if stored_by_side.get(side, 0) < rreq:
                        if self.relic_loss_mode == "reset":
                            self._relic_hold_ticks[side] = 0
                        continue
                    if ready_stored_by_side.get(side, 0) >= rreq:
                        self._relic_hold_ticks[side] = self._relic_hold_ticks.get(side, 0) + 1
                    else:
                        self._relic_hold_ticks.setdefault(side, 0)
                    if rhold_target is not None and self._relic_hold_ticks[side] >= rhold_target:
                        winners.add(side)

        # 6. Refresh per-seat objective memories after all state transitions
        w._refresh()
        for owner in sorted(w.players):
            self._sync_sight(w, owner)

        return winners

    def sync(self, w) -> None:
        """Refresh every seat's objective memory from the world's current sight.

        Idempotent for an unchanged world. A host calls it once at the very end of a tick,
        after eliminations and diplomacy, so a later ``observe`` never changes the state."""
        self._ensure_valid(w)
        if self._syncing:
            return
        self._syncing = True
        try:
            w._refresh()
            for owner in sorted(w.players):
                self._sync_sight(w, owner)
        finally:
            self._syncing = False

    def state(self) -> dict:
        """Return a fully JSON-serializable snapshot of all objective state."""
        return {
            "schema": STATE_SCHEMA,
            "config": deepcopy(self._config),
            "tick": self._last_tick,
            "sites": [
                {
                    "id": s.id,
                    "pos": [s.pos[0], s.pos[1]],
                    "radius": s.radius,
                    "owner_side": s.owner_side,
                    "capturing_side": s.capturing_side,
                    "progress_ticks": s.progress_ticks,
                    "contested": s.contested,
                    "disrupted": s.disrupted,
                    "status": s.status,
                }
                for s in (self._sites[k] for k in sorted(self._sites))
            ],
            "relics": [
                {
                    "id": r.id,
                    "state": r.state,
                    "pos": [r.pos[0], r.pos[1]],
                    "carrier": r.carrier,
                    "depository": r.depository,
                    "owner": r.owner,
                }
                for r in (self._relics[k] for k in sorted(self._relics))
            ],
            "timers": {
                "site_hold_ticks": {
                    str(side): self._site_hold_ticks[side]
                    for side in sorted(self._site_hold_ticks)
                },
                "relic_hold_ticks": {
                    str(side): self._relic_hold_ticks[side]
                    for side in sorted(self._relic_hold_ticks)
                },
            },
            "income_acc": {
                str(owner): list(self._income_acc[owner])
                for owner in sorted(self._income_acc)
            },
            "memory": {
                str(owner): {
                    "sites": {
                        str(sid): deepcopy(mem)
                        for sid, mem in sorted(self._site_memory.get(owner, {}).items())
                    },
                    "relics": {
                        str(rid): deepcopy(mem)
                        for rid, mem in sorted(self._relic_memory.get(owner, {}).items())
                    },
                }
                for owner in sorted(set(self._site_memory) | set(self._relic_memory))
            },
            "aim": {
                str(uid): [pt[0], pt[1]]
                for uid, pt in sorted(self._aim.items())
            },
        }

    @classmethod
    def from_state(cls, data: dict) -> Objectives:
        """Reconstruct an Objectives instance from a serialized state() dict."""
        if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA:
            raise ValueError(f"expected state schema {STATE_SCHEMA!r}")
        obj = cls(data["config"])
        obj._last_tick = integer(data["tick"])

        raw_sites = data.get("sites")
        if not isinstance(raw_sites, list) or not all(isinstance(r, dict) for r in raw_sites):
            raise ValueError("state sites must be a list of dicts")
        sites_by_id = {row["id"]: row for row in raw_sites}
        if len(sites_by_id) != len(raw_sites) or set(sites_by_id) != set(obj._sites):
            raise ValueError("site state does not match config")
        for sid, site in obj._sites.items():
            row = sites_by_id[sid]
            site.owner_side = None if row["owner_side"] is None else integer(row["owner_side"], -1 << 63)
            site.capturing_side = (None if row["capturing_side"] is None
                                   else integer(row["capturing_side"], -1 << 63))
            site.progress_ticks = integer(row["progress_ticks"])
            site.contested = _boolean(row["contested"], "contested")
            site.disrupted = _boolean(row["disrupted"], "disrupted")
            if row["status"] not in ("neutral", "capturing", "controlled", "contested"):
                raise ValueError(f"invalid site status {row['status']!r}")
            site.status = row["status"]

        raw_relics = data.get("relics")
        if not isinstance(raw_relics, list) or not all(isinstance(r, dict) for r in raw_relics):
            raise ValueError("state relics must be a list of dicts")
        relics_by_id = {row["id"]: row for row in raw_relics}
        if len(relics_by_id) != len(raw_relics) or set(relics_by_id) != set(obj._relics):
            raise ValueError("relic state does not match config")
        obj._carrier_relic.clear()
        for rid, r in obj._relics.items():
            row = relics_by_id[rid]
            if row["state"] not in ("ground", "carried", "stored"):
                raise ValueError(f"invalid relic state {row['state']!r}")
            r.state = row["state"]
            r.pos = _point(row["pos"], f"relic[{rid}].pos")
            r.carrier = integer(row["carrier"])
            r.depository = integer(row["depository"])
            r.owner = integer(row["owner"])
            if r.state == "ground":
                if r.carrier or r.depository or r.owner:
                    raise ValueError(f"ground relic {rid} must have zero carrier/depository/owner")
            elif r.state == "carried":
                if r.carrier <= 0 or r.depository or r.owner <= 0 or r.carrier in obj._carrier_relic:
                    raise ValueError(f"invalid carrier state for relic {rid}")
                obj._carrier_relic[r.carrier] = rid
            else:
                if r.depository <= 0 or r.carrier or r.owner <= 0:
                    raise ValueError(f"invalid depository state for relic {rid}")

        timers = data.get("timers")
        if not isinstance(timers, dict):
            raise ValueError("state timers must be a dict")
        obj._site_hold_ticks = {
            int(k): integer(v) for k, v in timers["site_hold_ticks"].items()
        }
        obj._relic_hold_ticks = {
            int(k): integer(v) for k, v in timers["relic_hold_ticks"].items()
        }
        income_acc = data.get("income_acc")
        if not isinstance(income_acc, dict):
            raise ValueError("state income_acc must be a dict")
        obj._income_acc = {}
        for k, v in income_acc.items():
            if not isinstance(v, (list, tuple)) or len(v) != len(RESOURCES):
                raise ValueError("income_acc entries must be 4-element integer vectors")
            obj._income_acc[int(k)] = [integer(x) for x in v]
        memory = data.get("memory")
        if not isinstance(memory, dict):
            raise ValueError("state memory must be a dict")
        obj._site_memory = {}
        obj._relic_memory = {}
        for owner_s, mem in memory.items():
            owner = int(owner_s)
            obj._site_memory[owner] = {
                int(sid): deepcopy(val) for sid, val in mem["sites"].items()
            }
            obj._relic_memory[owner] = {
                int(rid): deepcopy(val) for rid, val in mem["relics"].items()
            }
        aim = data.get("aim")
        if not isinstance(aim, dict):
            raise ValueError("state aim must be a dict")
        obj._aim = {
            int(uid): _point(pt, "aim")
            for uid, pt in aim.items()
        }
        return obj


__all__ = [
    "OBJECTIVE_VERBS",
    "ObjectiveView",
    "Objectives",
    "RelicSpec",
    "RelicView",
    "SCHEMA",
    "STATE_SCHEMA",
    "SiteSpec",
    "SiteView",
]
