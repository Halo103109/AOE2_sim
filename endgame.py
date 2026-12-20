"""Configurable match settlement: resignation, elimination, monuments and time.

The module only reads and edits public ``World`` state. A controller runs a
world tick without the built-in settlement, then calls ``Endgame.finish(w)``
after movement, damage and production. An empty configuration reproduces
``World._finish`` for the world's own ``victory`` mode, outcome and events
included. See ``sim/endgame.md`` for the JSON format and conventions.
"""
from __future__ import annotations

from copy import deepcopy
from math import isfinite

from . import economy

MODES = ("sandbox", "conquest", "last_standing")
COMPONENTS = ("units", "buildings", "delivered", "techs", "age", "losses", "wonder")
SCHEMA = "sim.endgame.v1"
DEFAULTS = {
    "victory": None,                # None follows World.victory
    "await_shots": True,            # elimination waits until no projectile is in flight
    "credit": "team",               # "team": the whole side wins; "survivors": only active seats
    "detail": False,                # add reason (and scores/tied) to World.outcome
    "alive": {
        "units": "all",             # "all" or a list of groups/kinds of mobile units
        "garrisoned": True,         # units inside a carrier or building count
        "producers": True,          # completed buildings that train any unit type
        "economy": False,           # completed buildings that train a gatherer
        "buildings": [],            # further completed building kinds
        "foundations": False,       # unfinished buildings of the kinds above count
    },
    "resign": {"allowed": True, "mode": "remove"},
    "eliminated": "keep",           # "keep" (legacy), "remove" or "kill"
    "wonder": None,                 # {"kinds": [...], "hold_s": s, "tie": "draw"|"continue"}
    "objective": {"tie": "draw"},   # used only when the world carries w.objectives
    "time": {"limit_s": None, "tiebreak": "timeout"},
    "score": {"weights": {"units": 1, "buildings": 1, "delivered": 1},
              "aggregate": "sum", "margin": 0},
}


def _keys(value, allowed, where):
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be an object")
    unknown = set(value) - set(allowed)
    if unknown:
        raise ValueError(f"unknown {where} keys: {sorted(map(str, unknown))}")
    if not all(isinstance(k, str) for k in value):
        raise ValueError(f"{where} keys must be strings")


def _flag(value, where):
    if type(value) is not bool:
        raise ValueError(f"{where} must be true or false")
    return value


def _choice(value, options, where):
    if not isinstance(value, str) or value not in options:
        raise ValueError(f"{where} must be one of {list(options)}")
    return value


def _real(value, where, minimum=None):
    if type(value) not in (int, float) or not isfinite(value) or (
            minimum is not None and value < minimum):
        raise ValueError(f"{where} must be a finite number" +
                         (f" >= {minimum}" if minimum is not None else ""))
    return value


def _names(value, where, *, empty=True):
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{where} must be a list of names")
    if len(set(value)) != len(value) or (not empty and not value):
        raise ValueError(f"{where} must be unique" + ("" if empty else " and not empty"))
    return list(value)


def normalize(config):
    """Validate a JSON configuration and return it with every default filled in."""
    if config is None:
        config = {}
    _keys(config, DEFAULTS, "endgame")
    out = deepcopy(DEFAULTS)
    if config.get("victory") is not None:
        out["victory"] = _choice(config["victory"], MODES, "victory")
    for key in ("await_shots", "detail"):
        if key in config:
            out[key] = _flag(config[key], key)
    if "credit" in config:
        out["credit"] = _choice(config["credit"], ("team", "survivors"), "credit")
    if "eliminated" in config:
        out["eliminated"] = _choice(config["eliminated"], ("keep", "remove", "kill"), "eliminated")

    if "alive" in config:
        alive = config["alive"]
        _keys(alive, DEFAULTS["alive"], "alive")
        for key in ("garrisoned", "producers", "economy", "foundations"):
            if key in alive:
                out["alive"][key] = _flag(alive[key], f"alive.{key}")
        if "units" in alive:
            units = alive["units"]
            out["alive"]["units"] = "all" if units == "all" else _names(units, "alive.units")
        if "buildings" in alive:
            out["alive"]["buildings"] = _names(alive["buildings"], "alive.buildings")

    if "resign" in config:
        resign = config["resign"]
        _keys(resign, DEFAULTS["resign"], "resign")
        if "allowed" in resign:
            out["resign"]["allowed"] = _flag(resign["allowed"], "resign.allowed")
        if "mode" in resign:
            out["resign"]["mode"] = _choice(resign["mode"], ("remove", "kill"), "resign.mode")

    if config.get("wonder") is not None:
        wonder = config["wonder"]
        _keys(wonder, ("kinds", "hold_s", "tie"), "wonder")
        if "kinds" not in wonder or "hold_s" not in wonder:
            raise ValueError("wonder requires kinds and hold_s")
        out["wonder"] = {"kinds": _names(wonder["kinds"], "wonder.kinds", empty=False),
                         "hold_s": _real(wonder["hold_s"], "wonder.hold_s", 0),
                         "tie": _choice(wonder.get("tie", "draw"), ("draw", "continue"),
                                        "wonder.tie")}

    if "objective" in config:
        objective = config["objective"]
        _keys(objective, DEFAULTS["objective"], "objective")
        if "tie" in objective:
            out["objective"]["tie"] = _choice(objective["tie"], ("draw", "continue"),
                                              "objective.tie")

    if "time" in config:
        time = config["time"]
        _keys(time, DEFAULTS["time"], "time")
        if time.get("limit_s") is not None:
            out["time"]["limit_s"] = _real(time["limit_s"], "time.limit_s", 0)
            if not out["time"]["limit_s"]:
                raise ValueError("time.limit_s must be positive")
        if "tiebreak" in time:
            out["time"]["tiebreak"] = _choice(time["tiebreak"], ("timeout", "score", "draw"),
                                              "time.tiebreak")

    if "score" in config:
        score = config["score"]
        _keys(score, DEFAULTS["score"], "score")
        if "weights" in score:
            weights = score["weights"]
            _keys(weights, COMPONENTS, "score.weights")
            out["score"]["weights"] = {k: _real(v, f"score.weights.{k}")
                                       for k, v in weights.items()}
        if "aggregate" in score:
            out["score"]["aggregate"] = _choice(score["aggregate"], ("sum", "mean", "max"),
                                                "score.aggregate")
        if "margin" in score:
            out["score"]["margin"] = _real(score["margin"], "score.margin", 0)
    return out


def side_label(slot):
    return f"team:{slot.team}" if slot.team is not None else f"solo:{slot.id}"


class Endgame:
    """Settlement state for one match. Copy it together with the world to branch."""

    def __init__(self, config=None):
        self._raw = deepcopy(config) if config is not None else {}
        self.config = normalize(self._raw)
        self.pending = []           # owners whose resignation awaits the next finish()
        self.defeats = {}           # owner -> {"tick": t, "cause": "resigned"|"eliminated"}
        self.wonders = {}           # building id -> {"owner": k, "kind": name, "start": t}
        self.tick = None            # last tick processed by finish()
        self.roster = None          # [[owner, side label], ...] of the bound world
        self.outcome = None
        self.reason = None
        self.tied = []

    # ----- configuration bound to the world -----------------------------------------
    def mode(self, w):
        return self.config["victory"] or w.victory

    def _roster(self, w):
        return [[k, side_label(p.slot)] for k, p in w.players.items()]

    def _bind(self, w):
        types = w.rules.types
        # Derived from the rules every time, so they never enter the saved state. A type
        # may name further production buildings in an optional ``producers`` tuple.
        makers, recovery = set(), set()
        for s in types.values():
            sites = {s.producer} | set(getattr(s, "producers", None) or ())
            sites.discard("")
            makers |= sites
            if s.gathers:
                recovery |= sites
        self._makers, self._recovery = frozenset(makers), frozenset(recovery)
        roster = self._roster(w)
        if self.roster is not None:
            if roster != self.roster:
                raise ValueError("endgame state belongs to a different roster")
            return
        mode = self.mode(w)
        cfg = self.config
        groups = {s.group for s in types.values()}
        if mode == "sandbox":
            if cfg["wonder"] or cfg["time"]["tiebreak"] != "timeout":
                raise ValueError("sandbox decides no winners: wonder and tiebreaks need a "
                                 "competitive victory mode")
        elif len({p.slot.side for p in w.players.values()}) < 2:
            raise ValueError("competitive modes require at least two different sides")
        limit_s = cfg["time"]["limit_s"]
        if limit_s is not None and w.ticks(limit_s) != w.limit:
            raise ValueError("time.limit_s must match World(limit_s): the controller sets both "
                             "from one value")
        units = cfg["alive"]["units"]
        if units != "all":
            for name in units:
                if name not in groups and not (name in types and not types[name].footprint):
                    raise ValueError(f"alive.units: unknown unit group or kind {name!r}")
        for name in cfg["alive"]["buildings"] + (cfg["wonder"] or {}).get("kinds", []):
            if name not in types or not types[name].footprint:
                raise ValueError(f"unknown building kind {name!r}")
        self.roster = roster

    def _limit(self, w):
        limit_s = self.config["time"]["limit_s"]
        return w.limit if limit_s is None else w.ticks(limit_s)

    # ----- requests -----------------------------------------------------------------
    def resign(self, w, owner):
        """Queue a resignation for the next finish(). Returns '' or a refusal reason."""
        if self.outcome is not None or w.outcome is not None:
            return "finished"
        if not self.config["resign"]["allowed"]:
            return "disabled"
        if self.mode(w) == "sandbox":
            return "sandbox"
        if type(owner) is not int or owner not in w.players:
            return "unknown_player"
        if w.players[owner].defeated:
            return "defeated"
        if owner in self.pending:
            return "pending"
        self.pending.append(owner)
        return ""

    # ----- settlement -----------------------------------------------------------------
    def finish(self, w):
        """Settle the tick that just ran. Returns World.outcome (None while running)."""
        if w.outcome is not None:
            if self.outcome is not None and w.outcome == self.outcome:
                return w.outcome
            raise ValueError("world was settled outside this endgame")
        if self.outcome is not None:
            raise ValueError("endgame state is ahead of the world")
        if self.tick is not None and w.tick <= self.tick:
            raise ValueError("finish() runs once per tick, after the world steps")
        self._bind(w)
        self.tick = w.tick
        mode = self.mode(w)
        resigned = sorted(set(self.pending))
        self.pending = []
        for owner in resigned:
            if not w.players[owner].defeated:
                self._defeat(w, owner, "resigned", self.config["resign"]["mode"])
        if mode != "sandbox":
            living = {u.owner for u in w.units.values() if self._alive(w, u, mode)}
            for k, p in w.players.items():
                if k not in living and not p.defeated:
                    self._defeat(w, k, "eliminated", self.config["eliminated"])
        self._track_wonders(w)
        outcome = self._decide(w, mode, bool(resigned))
        if outcome is not None:
            w.outcome = outcome
            self.outcome = deepcopy(outcome)
            w.event("ended", 0, **outcome)
        return w.outcome

    def _alive(self, w, u, mode):
        if mode == "last_standing":
            return True
        rule = self.config["alive"]
        spec = w.spec(u)
        if not spec.footprint:
            if u.inside and not rule["garrisoned"]:
                return False
            return rule["units"] == "all" or spec.group in rule["units"] or u.kind in rule["units"]
        if u.builders_needed and not rule["foundations"]:
            return False
        return (u.kind in rule["buildings"] or (rule["producers"] and u.kind in self._makers)
                or (rule["economy"] and u.kind in self._recovery))

    def _defeat(self, w, owner, cause, cleanup):
        p = w.players[owner]
        p.defeated = True
        self.defeats[owner] = {"tick": w.tick, "cause": cause}
        if cleanup == "keep":
            # Structures stay on the map, but nothing of theirs may train or research.
            self._halt(w, owner)
            removed = voided = 0
        else:
            removed, voided = self._clear(w, owner, cleanup)
        if cause == "resigned":
            w.event("resigned", 0, owner=owner, mode=cleanup, removed=removed, voided=voided)
            w.event("defeated", 0, owner=owner, reason="resigned")
        else:
            # The legacy payload is kept so an empty configuration replays exactly.
            w.event("defeated", 0, owner=owner)
            if cleanup != "keep":
                w.event("cleared", 0, owner=owner, mode=cleanup, removed=removed, voided=voided)

    @staticmethod
    def _halt(w, owner):
        """Settle queues like economy.on_death: release reserved pop, keep the payment spent."""
        p = w.players[owner]
        for u in sorted((u for u in w.units.values() if u.owner == owner and u.queue),
                        key=lambda u: u.id):
            for job in u.queue:
                p.reserved -= job.pop
                p.log_cost("interrupted", job.spent)
                w.event("interrupted", u.id, item=job.item)
            u.queue.clear()

    def _clear(self, w, owner, mode):
        """Remove or kill every entity of a seat, passengers first, and void its fire."""
        own = [u for u in w.units.values() if u.owner == owner]
        own.sort(key=lambda u: (not u.inside, bool(w.spec(u).footprint), u.id))
        gone = set()
        for u in own:
            if u.id not in w.units:
                continue
            gone.add(u.id)
            if mode == "kill":
                host = w.units.get(u.inside) if u.inside else None
                w.kill(u, 0, "resigned")
                if host is not None and host.id in w.units:
                    # World.kill only empties carriers through their own death.
                    host.capacity_used -= 1
            else:
                self._remove(w, u)
        before = len(w.shots)
        w.shots = [s for s in w.shots if s.owner != owner and s.target not in gone]
        for p in w.players.values():
            p.work_seen = {a: b for a, b in p.work_seen.items() if a not in gone and b not in gone}
        w._dirty = True
        return len(gone), before - len(w.shots)

    @staticmethod
    def _remove(w, u):
        """Same bookkeeping as World.kill, without a death or a combat loss.

        Afterwards an optional ``w.on_removed(unit)`` lets other modules release state.
        """
        spec = w.spec(u)
        p = w.players[u.owner]
        host = w.units.get(u.inside) if u.inside else None
        if host is not None:
            host.capacity_used -= 1
        p.pop -= spec.pop
        if not u.builders_needed:
            p.housing -= spec.housing
        if spec.footprint:
            w.grid.remove(u.pos, spec)
        w.event("removed", u.id, owner=u.owner, kind_name=u.kind, pos=u.pos, reason="resigned")
        del w.units[u.id]
        economy.on_death(w, u, 0)
        w._dirty = True
        hook = getattr(w, "on_removed", None)
        if callable(hook):
            hook(u)

    def _track_wonders(self, w):
        rule = self.config["wonder"]
        if not rule or self.mode(w) == "sandbox":
            return
        standing = {u.id: u for u in w.units.values()
                    if u.kind in rule["kinds"] and not u.builders_needed
                    and not w.players[u.owner].defeated}
        for uid, timer in sorted(self.wonders.items()):
            u = standing.get(uid)
            if u is None or u.owner != timer["owner"] or u.kind != timer["kind"]:
                cause = ("destroyed" if u is None and uid not in w.units else
                         "captured" if w.units[uid].owner != timer["owner"] else
                         "defeated" if w.players[timer["owner"]].defeated else "changed")
                del self.wonders[uid]
                w.event("wonder_reset", uid, owner=timer["owner"], kind_name=timer["kind"],
                        held=w.tick - timer["start"], cause=cause)
        for uid, u in sorted(standing.items()):
            if uid not in self.wonders:
                self.wonders[uid] = {"owner": u.owner, "kind": u.kind, "start": w.tick}
                w.event("wonder_started", uid, owner=u.owner, kind_name=u.kind, pos=u.pos,
                        due=w.tick + w.ticks(rule["hold_s"]))

    def _held(self, w, timer):
        return w.tick - timer["start"]

    def goals(self, w):
        """Active sides that met the controller's objectives this tick (``w.goal_sides``)."""
        if getattr(w, "objectives", None) is None or self.mode(w) == "sandbox":
            return set()
        raw = getattr(w, "goal_sides", None) or ()
        if isinstance(raw, (str, bytes, dict)) or not hasattr(raw, "__iter__"):
            raise ValueError("w.goal_sides must be a collection of Slot.side values")
        sides = {p.slot.side for p in w.players.values()}
        try:
            goals = set(raw)
        except TypeError:
            raise ValueError("w.goal_sides must hold Slot.side integers") from None
        if any(type(side) is not int or side not in sides for side in goals):
            raise ValueError("w.goal_sides contains an unknown side")
        return {p.slot.side for p in w.players.values() if not p.defeated} & goals

    def _ripe(self, w):
        if not self.config["wonder"]:
            return set()
        hold = w.ticks(self.config["wonder"]["hold_s"])
        return {w.players[t["owner"]].slot.side for t in self.wonders.values()
                if self._held(w, t) >= hold}

    def _decide(self, w, mode, resigned):
        cfg = self.config
        limit = self._limit(w)
        result = None
        goals = self.goals(w)
        if mode != "sandbox":
            sides = {p.slot.side for p in w.players.values() if not p.defeated}
            ripe = self._ripe(w)
            reached = ripe | goals
            if len(sides) <= 1 and (not cfg["await_shots"] or not w.shots):
                result = self._result(w, "win" if sides else "draw", sides,
                                      "resign" if resigned else mode)
            elif reached:
                reason = "+".join(name for name, group in (("wonder", ripe), ("objective", goals))
                                  if group)
                if len(reached) == 1:
                    result = self._result(w, "win", reached, reason)
                else:
                    # Several sides at once: each rule's tie setting applies when it alone is
                    # involved; a mix of wonder and objective continues only if both allow it.
                    ties = {cfg["wonder"]["tie"]} if ripe else set()
                    if goals:
                        ties.add(cfg["objective"]["tie"])
                    if ties != {"continue"}:
                        result = self._result(w, "draw", set(), reason, tied=reached)
        if result is None and w.tick >= limit:
            tiebreak = cfg["time"]["tiebreak"]
            if tiebreak == "timeout" or mode == "sandbox":
                result = self._result(w, "timeout", set(), "timeout")
            elif tiebreak == "draw":
                result = self._result(w, "draw", set(), "time",
                                      tied={p.slot.side for p in w.players.values()
                                            if not p.defeated})
            else:
                table = self.scores(w)
                eligible = [(row["score"], side) for side, row in table.items() if row["active"]]
                if not eligible:
                    result = self._result(w, "draw", set(), "score", scores=table)
                else:
                    best = max(s for s, _ in eligible)
                    top = {side for s, side in eligible if best - s <= cfg["score"]["margin"]}
                    result = self._result(w, "win" if len(top) == 1 else "draw",
                                          top if len(top) == 1 else set(), "score",
                                          tied=top if len(top) > 1 else (), scores=table)
        return result

    def _result(self, w, status, sides, reason, *, tied=(), scores=None):
        team = self.config["credit"] == "team"
        winners = [k for k, p in w.players.items() if p.slot.side in sides
                   and (team or not p.defeated)]
        self.reason = reason
        self.tied = sorted(k for k, p in w.players.items() if p.slot.side in tied)
        outcome = {"status": status, "winners": winners}
        if self.config["detail"]:
            outcome["reason"] = reason
            if self.tied:
                outcome["tied"] = list(self.tied)
            if scores is not None:
                outcome["scores"] = {self._label(w, side): row["score"]
                                     for side, row in scores.items()}
        return outcome

    # ----- public reports -------------------------------------------------------------
    @staticmethod
    def _label(w, side):
        return next(side_label(p.slot) for p in w.players.values() if p.slot.side == side)

    def components(self, w, owner):
        """Explainable per-seat quantities. Values are resource totals or plain counts."""
        p = w.players[owner]
        own = [u for u in w.units.values() if u.owner == owner]
        cost = lambda spec: sum(spec.cost)
        held = [self._held(w, t) for t in self.wonders.values() if t["owner"] == owner]
        return {
            "units": sum(cost(w.spec(u)) for u in own if not w.spec(u).footprint),
            "buildings": sum(cost(w.spec(u)) for u in own
                             if w.spec(u).footprint and not u.builders_needed),
            "delivered": sum(p.totals.get("delivered", (0, 0, 0, 0))),
            "techs": len(p.techs) - len(p.slot.techs),
            "age": p.age,
            "losses": sum(n * cost(w.rules.types[kind]) for (k, kind), n in
                          sorted(w.losses.items()) if k == owner and kind in w.rules.types),
            "wonder": max(held, default=0) / w.hz,
        }

    def scores(self, w):
        """Side -> {"score", "active", "players": {owner: {"score", "parts"}}}."""
        weights = self.config["score"]["weights"]
        table = {}
        for k, p in w.players.items():
            parts = self.components(w, k)
            value = sum(weights.get(name, 0) * parts[name] for name in COMPONENTS)
            row = table.setdefault(p.slot.side, {"active": False, "players": {}})
            row["active"] |= not p.defeated
            row["players"][k] = {"score": value, "parts": parts}
        how = self.config["score"]["aggregate"]
        for row in table.values():
            values = [r["score"] for r in row["players"].values()]
            row["score"] = (sum(values) if how == "sum" else max(values) if how == "max"
                            else sum(values) / len(values))
        return table

    def standings(self, w):
        """Public settlement facts for a referee or a scoreboard. JSON serializable."""
        limit = self._limit(w)
        hold = w.ticks(self.config["wonder"]["hold_s"]) if self.config["wonder"] else None
        table = self.scores(w)
        sides = []
        for side, row in table.items():
            wonders = [{"owner": t["owner"], "kind": t["kind"], "since_s": t["start"] / w.hz,
                        "held_s": self._held(w, t) / w.hz,
                        "remaining_s": max(0, hold - self._held(w, t)) / w.hz}
                       for uid, t in sorted(self.wonders.items())
                       if w.players[t["owner"]].slot.side == side]
            sides.append({"side": self._label(w, side), "active": row["active"],
                          "score": row["score"], "wonders": wonders,
                          "players": sorted(row["players"])})
        players = []
        for k, p in w.players.items():
            gone = self.defeats.get(k)
            status = gone["cause"] if gone else "defeated" if p.defeated else "active"
            players.append({"id": k, "side": side_label(p.slot), "status": status,
                            "since_tick": gone["tick"] if gone else None,
                            "resign_pending": k in self.pending,
                            "score": table[p.slot.side]["players"][k]["score"],
                            "parts": table[p.slot.side]["players"][k]["parts"]})
        return {"tick": w.tick, "time_s": w.time, "mode": self.mode(w),
                "limit_s": limit / w.hz, "remaining_s": max(0, limit - w.tick) / w.hz,
                "outcome": deepcopy(w.outcome), "reason": self.reason, "tied": list(self.tied),
                "sides": sides, "players": players,
                "objectives": getattr(w, "objectives", None) is not None,
                "goal_sides": sorted(self._label(w, side) for side in self.goals(w)),
                "weights": dict(self.config["score"]["weights"]),
                "aggregate": self.config["score"]["aggregate"]}

    # ----- persistence ----------------------------------------------------------------
    def state(self):
        """Complete JSON-serializable state. ``Endgame.load(state)`` restores it."""
        return {"schema": SCHEMA, "config": deepcopy(self._raw), "tick": self.tick,
                "roster": deepcopy(self.roster), "pending": list(self.pending),
                "defeats": [{"owner": k, **v} for k, v in sorted(self.defeats.items())],
                "wonders": [{"id": uid, **t} for uid, t in sorted(self.wonders.items())],
                "outcome": deepcopy(self.outcome), "reason": self.reason,
                "tied": list(self.tied)}

    @classmethod
    def load(cls, state):
        _keys(state, ("schema", "config", "tick", "roster", "pending", "defeats", "wonders",
                      "outcome", "reason", "tied"), "endgame state")
        if state.get("schema") != SCHEMA:
            raise ValueError(f"expected {SCHEMA}")
        self = cls(state.get("config") or {})

        def ident(v, minimum=1):
            if type(v) is not int or v < minimum:
                raise ValueError("invalid identifier in endgame state")
            return v
        tick = state.get("tick")
        self.tick = None if tick is None else ident(tick, 0)
        roster = state.get("roster")
        if roster is not None:
            if (not isinstance(roster, list) or not all(
                    isinstance(r, list) and len(r) == 2 and isinstance(r[1], str) for r in roster)):
                raise ValueError("invalid roster")
            self.roster = [[ident(k), label] for k, label in roster]
        self.pending = [ident(k) for k in state.get("pending", [])]
        for row in state.get("defeats", []):
            _keys(row, ("owner", "tick", "cause"), "defeat")
            self.defeats[ident(row["owner"])] = {
                "tick": ident(row["tick"], 0),
                "cause": _choice(row["cause"], ("resigned", "eliminated"), "cause")}
        for row in state.get("wonders", []):
            _keys(row, ("id", "owner", "kind", "start"), "wonder timer")
            if not isinstance(row["kind"], str):
                raise ValueError("invalid wonder kind")
            self.wonders[ident(row["id"])] = {"owner": ident(row["owner"]), "kind": row["kind"],
                                              "start": ident(row["start"], 0)}
        outcome = state.get("outcome")
        if outcome is not None and (not isinstance(outcome, dict) or
                                    outcome.get("status") not in ("win", "draw", "timeout")):
            raise ValueError("invalid outcome")
        self.outcome = deepcopy(outcome)
        self.reason = state.get("reason")
        self.tied = [ident(k) for k in state.get("tied", [])]
        if len(set(self.pending)) != len(self.pending):
            raise ValueError("duplicate pending resignation")
        return self
