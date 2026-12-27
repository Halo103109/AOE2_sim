"""Live fixed-tick driver. Wall time never changes the order of simulation events."""
from __future__ import annotations

from collections import Counter
from uuid import uuid4

from .. import viewer
from ..converted import TITLES, BOOK, WEAPONS
from ..economy import audit
from ..projectiles import Flight
from ..run import report
from .activity import carry_over, fallen, rows, witness
from .inspection import details
from .weapons import auras, effective, explosions

SPEEDS = (.25, .5, 1, 2, 4, 8, 16, 0)  # zero requests uncapped playback


class Battle:
    """Use the same public policies, World.issue and World.step as sim.run."""

    def __init__(self, scenario, *, parent=None):
        # Names one run and, for a branch, the exact state that it started from.
        self.run = dict(id=uuid4().hex, parent=parent)
        self.s = scenario
        self.world = scenario.world
        self.running = False
        self.speed = 1
        self.interventions = []
        self.error = ""
        self.decisions = Counter()
        self.orders = Counter()
        self.failed = Counter()
        self.approximations = Counter()
        self.latest = {}
        self.flight = {}
        self.hits = []
        self.impacts = []
        self.tracks = {}
        self._initial = self.world.checksum()
        self._catalog_rules = getattr(self.s, "catalog_rules", "")
        if self._catalog_rules:
            from ..maps.health import panel_modifiers
            self._map_civs = panel_modifiers(self.world.rules)

    @property
    def closed(self):
        return bool(self.world.outcome or self.error)

    def rule_info(self):
        """Keep the source catalog separate from the effective rule set in map diagnostics."""
        active = self.world.rules.fingerprint
        if self._catalog_rules:
            return dict(rules=self._catalog_rules, effectiveRules=active)
        return dict(rules=active)

    def info(self):
        beasts = self.world.systems.wildlife if self.world.systems else None
        rules = self.rule_info()
        provenance = TITLES[rules["rules"]]
        fixed = (dict(heights=self.world.grid.heights, trainingEligible=False)
                 if "mapKey" in self.s.source else {})
        if "effectiveRules" in rules:
            provenance += " · 地图建筑生命修正 " + rules["effectiveRules"][:8]
            fixed["mapCivModifiers"] = self._map_civs
        return dict(**({"wildlife": beasts.card()} if beasts else {}),
                    **fixed,
                    config=self.s.source, rows=list(self.world.grid.rows), hz=self.world.hz,
                    limit=self.world.limit, initial=self._initial, run=self.run, periods=self.s.periods,
                    scripts=self.s.scripts, **rules, provenance=provenance,
                    mechanics=BOOK if self.s.mode == "match" else WEAPONS,
                    label=self.world.rules.label)

    def status(self):
        return dict(tick=self.world.tick, speed=self.speed, running=self.running,
                    result=self.world.outcome, error=self.error, edits=len(self.interventions))

    def set_speed(self, value):
        if type(value) not in (int, float) or value not in SPEEDS:
            raise ValueError("倍速不在可选范围内")
        self.speed = value

    def start(self):
        if self.closed:
            raise ValueError("对局已结束，请重新开局")
        self.running = True

    def pause(self):
        self.running = False

    def amend(self, change):
        if self.running or self.closed:
            raise ValueError("只能在暂停的演练中干预")
        from .intervention import amend
        if len(self.interventions) >= 512:
            raise ValueError("本场干预次数过多")
        fresh, details = amend(self.world, change)
        if len(fresh.units) > 4096:
            raise ValueError("本场单位数量超过实时演练预算")
        self.tracks = carry_over(self.tracks, self.world, fresh)
        self.world = self.s.world = fresh
        if "mapKey" in self.s.source:
            from ..maps import fog
            fog.refresh(fresh, self.s.controllers)
        self.interventions.append(dict(tick=fresh.tick, change=change, details=details))
        return details

    def _step(self):
        w = self.world
        active = {k: w.observe(k) for k in sorted(w.players)
                  if not w.players[k].defeated and w.tick % self.s.periods[k] == 0}
        # Take every observation before the first controller can submit an order.
        batches = {}
        for k, view in active.items():
            policy = self.s.controllers[k]
            try:
                batch = tuple(policy(view))
                if "mapKey" in self.s.source:
                    seat = self.s.seats[k-1]
                    if seat.get("foodScout"):
                        from ..maps.explore import find_food
                        batch = find_food(policy, view, batch)
                    if seat.get("woodScout"):
                        from ..maps.explore import explore
                        batch = explore(policy, view, batch)
            except Exception as error:
                raise ValueError(f"席位 {k} · 第 {w.tick} 拍 · {error}") from error
            batches[k] = batch
            self.decisions[k] += 1
            self.orders[k] += len(batch)
            latest = dict(tick=w.tick, orders=len(batch), verbs=dict(Counter(o.verb for o in batch)))
            if k in self.s.scripts:
                calls = sum(policy.approximation_counts.values())
                self.approximations[k] += calls
                latest.update(steps=policy.steps, fired=len(policy.fired), xs=policy.xs_calls,
                              blocked=len(policy.blocked), rules=list(policy.fired[-8:]),
                              approximateCalls=calls, totalApproximateCalls=self.approximations[k])
            self.latest[k] = latest
        if batches:
            # A script may have reserved resources for a purchase refused by the World.
            # Settle only that seat's receipts, even for an empty scan, before the next tick.
            scans = {k: [] for k in batches if k in self.s.scripts}
            for receipt in w.issue(batches):
                seat, _, reason = receipt
                if seat in scans:
                    scans[seat].append(receipt)
                if reason:
                    self.failed[seat] += 1
            for seat, receipts in scans.items():
                self.s.controllers[seat].acknowledge(w.tick, receipts)
        with explosions(w) as self.impacts, witness(w, self.tracks):
            w.step()
        if "mapKey" in self.s.source:
            from ..maps import fog
            fog.refresh(w, self.s.controllers)
        # Legacy Shot has an aim and due tick, but no continuous trajectory.
        # Rendering estimates a segment, never mutating collision or hit timing.
        self.hits = []
        alive = {}
        for shot in w.shots:
            if hasattr(shot, "at"):
                continue
            key = id(shot)
            if key in self.flight:
                alive[key] = self.flight[key]
            elif shot.source in w.units:
                alive[key] = (shot, w.tick, w.units[shot.source].pos)
        for key, (shot, _, _) in self.flight.items():
            if key not in alive and getattr(shot, "due", 0) <= w.tick:
                self.hits.append(dict(pos=shot.aim, owner=str(shot.owner), source=f"u{shot.source}"))
        self.flight = alive
        if w.outcome:
            audit(w)
            self.running = False

    def advance(self, count, *, sampled=None):
        if self.closed or type(count) is not int or count < 1:
            raise ValueError("无法推进当前对局")
        for _ in range(count):
            try:
                self._step()
            except Exception as error:
                # A controller failure is terminal. Never substitute a built-in strategy.
                self.error = str(error)[:640] or type(error).__name__
                self.running = False
                break
            if sampled:
                sampled(self)
            if self.closed:
                break

    def single(self, decision=False, *, sampled=None):
        if self.running:
            raise ValueError("请先暂停")
        # Advance to the next decision boundary, preserving every physics tick.
        n = min((period - self.world.tick % period for k, period in self.s.periods.items()
                 if not self.world.players[k].defeated), default=1) if decision else 1
        self.advance(n, sampled=sampled)

    def snapshot(self, seat=None):
        w = self.world
        if seat is not None and (type(seat) is not int or seat not in w.players):
            raise ValueError("无效的观战席位")
        frame = viewer.frame(w, seat, seats=False)
        view = frame["views"]["ref" if seat is None else str(seat)]
        if seat is not None and "mapKey" in self.s.source:
            from ..maps import fog
            view["explored"] = fog.terrain(self.s.controllers[seat]).explored
        for row in view["stats"]:
            k = int(row["owner"])
            row.update(decisions=self.decisions[k], issued=self.orders[k],
                       rejected=self.failed[k], last=self.latest.get(k), defeated=w.players[k].defeated)
        if seat is None:
            flights = view.setdefault("flights", [])
            launched = {s.key: s for s in w.shots if isinstance(s, Flight)}
            for item in flights:
                # ``aim`` is the shot's own end point, after scatter and lead.
                shot = launched[item["id"]]
                item.update(source=f"u{shot.source}", kind=shot.kind, start=shot.origin)
            for shot, start, src in self.flight.values():
                t = min(1, max(0, (w.tick-start) / max(1, shot.due-start)))
                pos = [a+(b-a)*t for a, b in zip(src, shot.aim)]
                flights.append(dict(pos=pos, aim=shot.aim, owner=str(shot.owner),
                                    source=f"u{shot.source}", kind=shot.kind,
                                    start=src, estimated=True))
            if self.impacts:
                view["impacts"] = self.impacts
            if self.hits:
                view["arrivals"] = self.hits
        # The public unit handle is per owner. Do not turn contact handles into
        # referee identities or attach opponents' hidden orders to their marker.
        inspected = details(w) if seat is None else {}
        boosted = auras(w) if seat is None else {}
        view["defs"] = effective(w, view["units"])
        # Own units only, from what their own seat knows. A contact never gets these keys.
        seats = tuple(w.players) if seat is None else (seat,)
        acts = {k: rows(w, self.tracks, k) for k in seats}
        if dead := fallen(self.tracks, seats):
            view["fallen"] = dead
        for item in view["units"]:
            if "maxHp" not in item:
                continue
            k = int(item["owner"])
            spec = w.players[k].types[item["kind"]]
            item.update(acts[k].get(int(item["id"][1:]), {}))
            if seat is None:
                key = k, int(item["id"][1:])
                item.update(inspected.get(key, {}))
                if key in boosted:
                    item["aura"] = boosted[key]
            item.update(range=spec.reach if spec.attack else 0, attack=spec.attack,
                        armor=spec.armor, shield=spec.shield, speed=spec.speed)
        return dict(tick=w.tick, **view)

    def summary(self):
        return dict(status=self.status(), checksum=self.world.checksum(), result=report(self.world),
                    interventions=self.interventions, modified=bool(self.interventions),
                    decisions=dict(self.decisions), issued=dict(self.orders), rejected=dict(self.failed),
                    approximateCalls=dict(self.approximations), trainingEligible=False, calibrated=False)
