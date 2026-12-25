"""Optional market, tribute and trade-route module for a World.

The controller attaches ``Exchange(config)`` as ``w.exchange``. It routes the
``buy``/``sell``/``tribute``/``trade`` verbs to :meth:`Exchange.command`, calls
:meth:`Exchange.plan` for units whose order verb is ``trade``, calls
:meth:`Exchange.cancel` when another command replaces a route, and calls
:meth:`Exchange.on_death` for every destroyed unit. Nothing here imports World.

Accounting uses two positive vectors per player: ``trade_in`` (credited) and
``trade_out`` (debited). Stock = start + delivered + refund - spent + trade_in
- trade_out. Finer metrics live in :meth:`Exchange.state` only.

Trade permission. If the World offers ``partner(a, b)`` it decides tribute and
route permission. Otherwise ``w.allied`` is used. A defeated partner can
neither receive tribute nor keep a route running.

Fog rules. A route target is a seat-local contact handle of a currently
visible partner station. While travelling, the destination is read from the
seat's memory, never from referee state, so a station destroyed out of sight
changes nothing until the owner sees its position again.
"""
from __future__ import annotations

from copy import deepcopy
from math import floor, hypot, isfinite
from types import SimpleNamespace
from typing import NamedTuple

from .combat import separation, travel
from .aid import quote
from .economy import accelerator, kernels
from .model import Order, Tribute
from .rules import RESOURCES

SCHEMA = "sim.exchange.v1"
GOODS = tuple(r for r in RESOURCES if r != "gold")
GOLD = RESOURCES.index("gold")
REAL_ID = 1 << 32           # referee IDs are (owner << 32) + sequence
REACH = .85                 # same edge contact as a drop-off in sim.economy
VERBS = ("buy", "sell", "tribute", "trade")
PHASES = ("home", "out", "back")
ROUTE_KEYS = frozenset(("unit", "owner", "home", "dest", "handle", "own", "ship", "phase",
                        "cargo", "anchor", "span"))
STATE_KEYS = frozenset(("schema", "config", "prices", "routes", "metrics", "counts"))

DEFAULTS = {
    "market": "market",
    "dock": "dock",
    "trade_cart": "trade_cart",
    "trade_ship": "trade_ship",
    "lot": 100,
    "tribute_lot": None,          # None: same as lot
    "prices": {"food": 100, "wood": 100, "stone": 130},
    "price_min": 20,
    "price_max": 9999,
    "price_step": 3,
    "sell_fee": 30,               # percent of the post-trade price kept by the market
    "tribute_tax": 30,            # percent of a tribute that is destroyed
    "route_linear": .25,          # gold per tile of station distance
    "route_quadratic": .01,       # gold per squared tile
    "route_min_distance": 10.,
    "route_cap": 500,
    "cart_percent": 100,
    "ship_percent": 100,
    "own_routes": False,          # allow a route between two of one's own stations
}
VECTORS = ("market_bought", "market_paid", "market_sold", "market_earned", "tribute_sent",
           "tribute_received", "tribute_tax", "route_income", "route_lost")
COUNTS = ("buys", "sells", "tributes", "trips", "routes_started", "routes_cancelled",
          "routes_ended")


class Quote(NamedTuple):
    """Public, immutable price for one lot of one good, in gold."""
    item: str
    lot: int
    buy: int
    sell: int


def _int(config, key, minimum, maximum=None):
    v = config[key]
    if type(v) is not int or v < minimum or (maximum is not None and v > maximum):
        raise ValueError(f"exchange {key} must be an integer in [{minimum}, {maximum}]")
    return v


def _float(config, key):
    v = config[key]
    if type(v) not in (int, float) or not isfinite(v) or v < 0:
        raise ValueError(f"exchange {key} must be a finite number >= 0")
    return float(v)


def normalize(config=None):
    """Validate a JSON-style mapping and return a fresh, complete configuration."""
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("exchange config must be a mapping")
    config = dict(config)
    if config.pop("schema", SCHEMA) != SCHEMA:
        raise ValueError(f"expected {SCHEMA}")
    unknown = set(config) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown exchange settings: {sorted(unknown)}")
    prices = config.get("prices", {})
    if not isinstance(prices, dict) or set(prices) - set(GOODS):
        raise ValueError(f"prices must map a subset of {GOODS}")
    out = {**deepcopy(DEFAULTS), **deepcopy(config)}
    out["prices"] = {**DEFAULTS["prices"], **prices}
    for key in ("market", "dock", "trade_cart", "trade_ship"):
        if out[key] is not None and (not isinstance(out[key], str) or not out[key]):
            raise ValueError(f"exchange {key} must be a type name or null")
    if not out["market"] and out["trade_cart"]:
        raise ValueError("trade_cart needs a market type")
    if not out["dock"] and out["trade_ship"]:
        raise ValueError("trade_ship needs a dock type")
    names = [out[k] for k in ("market", "dock", "trade_cart", "trade_ship") if out[k]]
    if len(names) != len(set(names)):
        raise ValueError("station and trader names must be distinct")
    _int(out, "lot", 1)
    if out["tribute_lot"] is None:
        out["tribute_lot"] = out["lot"]
    _int(out, "tribute_lot", 1)
    lo, hi = _int(out, "price_min", 1), _int(out, "price_max", 1)
    if hi < lo:
        raise ValueError("price_max must be >= price_min")
    _int(out, "price_step", 1)
    fee = _int(out, "sell_fee", 1, 99)
    if lo * (100 - fee) // 100 < 1:
        raise ValueError("price_min and sell_fee leave a worthless sale")
    _int(out, "tribute_tax", 0, 99)
    for item in GOODS:
        if type(out["prices"][item]) is not int or not lo <= out["prices"][item] <= hi:
            raise ValueError(f"start price for {item} must be an integer in range")
    for key in ("route_linear", "route_quadratic", "route_min_distance"):
        out[key] = _float(out, key)
    _int(out, "route_cap", 0)
    _int(out, "cart_percent", 0)
    _int(out, "ship_percent", 0)
    if type(out["own_routes"]) is not bool:
        raise ValueError("own_routes must be boolean")
    return out


def _bundle(index, amount):
    return tuple(amount if i == index else 0 for i in range(len(RESOURCES)))


def partner(w, a, b):
    """Trade permission between two seats. A truce is not a trade agreement."""
    rule = getattr(w, "partner", None)
    if callable(rule):
        return bool(rule(a, b))
    return w.allied(a, b)


def _finite(v, minimum=None):
    return (type(v) in (int, float) and isfinite(v)
            and (minimum is None or v >= minimum))


def _player_key(key):
    if not isinstance(key, str) or not key.isdigit() or str(int(key)) != key or int(key) < 1:
        raise ValueError(f"invalid player key {key!r}")
    return int(key)


class Exchange:
    """Shared market prices, tribute, and per-unit trade routes. Plain data only."""

    def __init__(self, config=None):
        self.config = normalize(config)
        self.prices = dict(self.config["prices"])
        self.routes = {}       # trader uid -> route record
        self.metrics = {}      # player -> {name: [food, wood, gold, stone]}
        self.counts = {}       # player -> {name: int}
        self._unbound = False  # restored state not yet checked against a World

    # ----- public read-only views -------------------------------------------------

    def quotes(self):
        """Current public price ladder. Identical until the next market trade."""
        lot = self.config["lot"]
        return tuple(Quote(item, lot, self._buy_price(item), self._sell_price(item))
                     for item in GOODS)

    def route_value(self, distance, ship=False):
        """Gold paid for one completed round trip between stations ``distance`` apart."""
        c = self.config
        percent = c["ship_percent"] if ship else c["cart_percent"]
        if (api := accelerator()) is not None:
            gold = api.route_value(distance, c["route_linear"], c["route_quadratic"],
                                   c["route_min_distance"], percent, c["route_cap"])
            if gold is not None:
                return gold
        if distance + 1e-9 < c["route_min_distance"]:
            return 0
        raw = c["route_linear"] * distance + c["route_quadratic"] * distance * distance
        return min(c["route_cap"], floor(raw * percent / 100 + 1e-9))

    def state(self):
        """Everything that influences future behaviour, as JSON-compatible data."""
        return {
            "schema": SCHEMA,
            "config": deepcopy(self.config),
            "prices": dict(self.prices),
            "routes": [dict(unit=uid, **deepcopy(r)) for uid, r in sorted(self.routes.items())],
            "metrics": {str(k): {n: list(v) for n, v in sorted(m.items())}
                        for k, m in sorted(self.metrics.items())},
            "counts": {str(k): dict(sorted(m.items())) for k, m in sorted(self.counts.items())},
        }

    @classmethod
    def restore(cls, state):
        """Inverse of :meth:`state`, e.g. after ``json.loads``.

        Checks structure, types, ranges and internal consistency here, and the
        binding to units, stations, handles and the World ledger in
        :meth:`bind`, which runs on first use with a World. This is not origin
        authentication: there is no signature, and a forged state that is
        consistent with the World it is applied to is accepted.
        """
        if not isinstance(state, dict) or state.get("schema") != SCHEMA or set(state) != STATE_KEYS:
            raise ValueError(f"expected {SCHEMA} state")
        ex = cls(state["config"])
        c = ex.config
        prices = state["prices"]
        if not isinstance(prices, dict) or set(prices) != set(GOODS) or any(
                type(v) is not int or not c["price_min"] <= v <= c["price_max"]
                for v in prices.values()):
            raise ValueError("invalid prices")
        ex.prices = dict(prices)
        if not isinstance(state["routes"], list):
            raise ValueError("routes must be a list")
        for row in state["routes"]:
            uid, route = ex._route_row(row)
            if uid in ex.routes:
                raise ValueError("duplicate route")
            ex.routes[uid] = route
        for name in ("metrics", "counts"):
            if not isinstance(state[name], dict):
                raise ValueError(f"{name} must be a mapping")
        for key, m in state["metrics"].items():
            if not isinstance(m, dict) or set(m) - set(VECTORS):
                raise ValueError("invalid metrics")
            for vector in m.values():
                if (not isinstance(vector, list) or len(vector) != len(RESOURCES)
                        or any(type(v) is not int or v < 0 for v in vector)):
                    raise ValueError("invalid metric vector")
            ex.metrics[_player_key(key)] = {n: list(v) for n, v in m.items()}
        for key, m in state["counts"].items():
            if not isinstance(m, dict) or set(m) - set(COUNTS) or any(
                    type(v) is not int or v < 0 for v in m.values()):
                raise ValueError("invalid counts")
            ex.counts[_player_key(key)] = dict(m)
        ex._unbound = True
        return ex

    def _route_row(self, row):
        c = self.config
        if not isinstance(row, dict) or set(row) != ROUTE_KEYS:
            raise ValueError("route fields")
        for key in ("unit", "owner", "home", "dest", "handle", "cargo"):
            if type(row[key]) is not int:
                raise ValueError(f"route {key} must be an integer")
        for key in ("own", "ship"):
            if type(row[key]) is not bool:
                raise ValueError(f"route {key} must be boolean")
        uid, owner, home, dest = row["unit"], row["owner"], row["home"], row["dest"]
        if (owner < 1 or min(uid, home, dest) < REAL_ID or uid >> 32 != owner
                or home >> 32 != owner or len({uid, home, dest}) != 3):
            raise ValueError("route identities")
        if row["own"]:
            if not c["own_routes"] or dest >> 32 != owner or row["handle"] != dest:
                raise ValueError("own route")
        elif dest >> 32 == owner or not 0 < row["handle"] < REAL_ID:
            raise ValueError("partner route")
        if not c["trade_ship" if row["ship"] else "trade_cart"]:
            raise ValueError("route for a disabled trader")
        if row["phase"] not in PHASES or row["cargo"] < 0:
            raise ValueError("route phase")
        if row["phase"] == "back":
            anchor, span = row["anchor"], row["span"]
            if (not isinstance(anchor, list) or len(anchor) != 2 or not all(map(_finite, anchor))
                    or not _finite(span, 0) or row["cargo"] != self.route_value(span, row["ship"])):
                raise ValueError("route cargo")
        elif row["anchor"] is not None or row["span"] is not None or row["cargo"]:
            raise ValueError("cargo outside the return leg")
        route = {k: (list(v) if k == "anchor" and v is not None else v)
                 for k, v in row.items() if k != "unit"}
        return uid, route

    def bind(self, w, gone=None):
        """Check restored routes and ledgers against ``w``. Raises ValueError, changes nothing.

        Uses referee data only to reject an inconsistent state. Nothing here is
        returned to a policy. ``gone`` is a unit that was just removed and is
        still checked as present, so a first use from on_death works.
        """
        c = self.config

        def unit(uid):
            found = w.units.get(uid)
            return gone if found is None and gone is not None and gone.id == uid else found

        for k in set(self.metrics) | set(self.counts):
            if k not in w.players:
                raise ValueError(f"unknown player {k}")
        for uid, r in sorted(self.routes.items()):
            owner = r["owner"]
            u, home = unit(uid), unit(r["home"])
            station = c["dock"] if r["ship"] else c["market"]
            if (owner not in w.players or not u or u.owner != owner or u.inside
                    or u.kind != c["trade_ship" if r["ship"] else "trade_cart"]):
                raise ValueError(f"route {uid}: trader mismatch")
            if u.order != Order(uid, "trade", r["handle"]):
                raise ValueError(f"route {uid}: order mismatch")
            if not home or home.owner != owner or home.kind != station or home.builders_needed:
                raise ValueError(f"route {uid}: home station mismatch")
            p = w.players[owner]
            target = unit(r["dest"])
            if r["own"]:
                if not target or target.owner != owner or target.kind != station:
                    raise ValueError(f"route {uid}: destination mismatch")
            elif p.identities.get(r["handle"]) != r["dest"] or r["dest"] >> 32 not in w.players:
                raise ValueError(f"route {uid}: handle mismatch")
            if r["phase"] == "back":
                ax, ay = r["anchor"]
                known = p.memory.get(r["dest"])
                if (not w.grid.contains((ax, ay))
                        or abs(hypot(home.x - ax, home.y - ay) - r["span"]) > 1e-9
                        or (known and tuple(known.pos) != (ax, ay))
                        or (target and tuple(target.pos) != (ax, ay))):
                    raise ValueError(f"route {uid}: cargo does not match the stations")
        try:
            self._ledger(w, gone)
        except AssertionError as e:
            raise ValueError(str(e)) from None
        self._unbound = False

    def _ensure(self, w, gone=None):
        if self._unbound:
            self.bind(w, gone)

    def check(self, w):
        """Ledger audit: player trade_in/trade_out must equal the detailed metrics."""
        self._ensure(w)
        self._ledger(w)

    def _ledger(self, w, gone=None):
        zero = (0, 0, 0, 0)
        for k, p in w.players.items():
            m = self.metrics.get(k, {})
            for i in range(len(RESOURCES)):
                def get(name):
                    return m.get(name, zero)[i]
                credit = sum(get(n) for n in ("market_bought", "market_earned", "tribute_received",
                                               "route_income"))
                debit = sum(get(n) for n in ("market_paid", "market_sold", "tribute_sent"))
                if (p.totals.get("trade_in", zero)[i] != credit
                        or p.totals.get("trade_out", zero)[i] != debit):
                    raise AssertionError(f"exchange ledger mismatch for {k} {RESOURCES[i]}")
        for i, kind in enumerate(RESOURCES):
            def total(name):
                return sum(m.get(name, zero)[i] for m in self.metrics.values())
            if total("tribute_sent") != total("tribute_received") + total("tribute_tax"):
                raise AssertionError(f"tribute not conserved for {kind}")
        for uid, r in self.routes.items():
            u = w.units.get(uid)
            if (not u or u.owner != r["owner"]) and not (gone is not None and gone.id == uid):
                raise AssertionError(f"stale route {uid}")

    # ----- commands ---------------------------------------------------------------

    def command(self, w, u, order):
        """Validate then apply. A non-empty reason means nothing was changed."""
        self._ensure(w)
        if not isinstance(order, Order) or order.verb not in VERBS:
            return "unknown"
        if (u is None or w.units.get(u.id) is not u or order.actor != u.id or u.inside
                or w.players[u.owner].defeated):
            return "unavailable"
        if order.verb == "trade":
            return self._start_route(w, u, order)
        c = self.config
        if u.kind != c["market"] or u.builders_needed:
            return "not_market"
        if order.verb == "tribute":
            return self._tribute(w, u, order)
        if order.item not in GOODS:
            return "not_tradable"
        p = w.players[u.owner]
        index, lot = RESOURCES.index(order.item), c["lot"]
        if order.verb == "buy":
            price, after = self._deal(order.item, sell=False)
            if p.stock[GOLD] < price:
                return "resources"
            paid, got = _bundle(GOLD, price), _bundle(index, lot)
            self._transfer(p, paid, got)
            self._add(u.owner, "market_paid", paid)
            self._add(u.owner, "market_bought", got)
            self._count(u.owner, "buys")
            self.prices[order.item] = after
            w.event("market_buy", u.id, owner=u.owner, item=order.item, amount=lot, gold=price)
        else:
            if p.stock[index] < lot:
                return "resources"
            gold, after = self._deal(order.item, sell=True)
            sold, got = _bundle(index, lot), _bundle(GOLD, gold)
            self._transfer(p, sold, got)
            self._add(u.owner, "market_sold", sold)
            self._add(u.owner, "market_earned", got)
            self._count(u.owner, "sells")
            self.prices[order.item] = after
            w.event("market_sell", u.id, owner=u.owner, item=order.item, amount=lot, gold=gold)
        return ""

    def _tribute(self, w, u, order):
        target = order.target
        if type(target) is not int or target not in w.players:
            return "unknown_player"
        if target == u.owner:
            return "self_tribute"
        if not partner(w, u.owner, target):
            return "not_partner"
        if w.players[target].defeated:
            return "defeated_player"
        if order.item not in RESOURCES:
            return "unknown_item"
        p, q = w.players[u.owner], w.players[target]
        index, lot = RESOURCES.index(order.item), self.config["tribute_lot"]
        aid = getattr(getattr(w, "systems", None), "aid", None)
        rate = self.config["tribute_tax"]
        if isinstance(order, Tribute):
            if not aid:
                return "aid_disabled"
            net, tax = self._taxed(True, order.amount, p.stock[index], aid.rate(p, rate))
            if net <= 0:
                return "resources"
            lot = net + tax
        else:
            if p.stock[index] < lot:
                return "resources"
            tax = self._taxed(False, lot, p.stock[index], rate)[1]
        sent, received = _bundle(index, lot), _bundle(index, lot - tax)
        self._transfer(p, sent, None)
        self._transfer(q, None, received)
        self._add(u.owner, "tribute_sent", sent)
        self._add(target, "tribute_received", received)
        self._add(u.owner, "tribute_tax", _bundle(index, tax))
        self._count(u.owner, "tributes")
        if aid:
            aid.credit(u.owner, target, index, lot - tax)
        w.event("tribute", u.id, owner=u.owner, recipient=target, item=order.item,
                amount=lot, tax=tax)
        return ""

    def _start_route(self, w, u, order):
        c = self.config
        if c["trade_cart"] and u.kind == c["trade_cart"]:
            station, ship = c["market"], False
        elif c["trade_ship"] and u.kind == c["trade_ship"]:
            station, ship = c["dock"], True
        else:
            return "not_trader"
        if not w.spec(u).speed or u.builders_needed:
            return "not_trader"
        public = Order(u.id, "trade", order.target)
        route = self.routes.get(u.id)
        if route and u.order == public and route["handle"] == order.target:
            # Repeating the active order is a no-op: no reset, no extra pay,
            # and no fresh look at a destination that may be out of sight.
            return ""
        found = self._resolve(w, u, order.target)
        if isinstance(found, str):
            return found
        dest, own, kind, pos, finished = found
        if kind != station or not finished:
            return "not_station"
        home = self._home(w, u, station, dest)
        if home is None:
            return "no_home_station"
        distance = hypot(home.x - pos[0], home.y - pos[1])
        if (distance + 1e-9 < c["route_min_distance"]
                or distance <= self._contact(w, u, home.kind) + self._contact(w, u, kind)):
            # A trader must never touch both stations from one spot.
            return "too_close"
        if route:
            self._drop(w, u, "routes_cancelled", "replaced")
        at_home = self._at(w, u, home.pos, home.kind)
        self.routes[u.id] = dict(owner=u.owner, home=home.id, dest=dest, handle=order.target,
                                 own=own, ship=ship, phase="out" if at_home else "home", cargo=0,
                                 anchor=None, span=None)
        self._count(u.owner, "routes_started")
        u.assign(public)
        return ""

    def _resolve(self, w, u, target):
        """Map a seat-local handle to (referee id, own, kind, pos, finished) or a reason."""
        if type(target) is not int or target <= 0:
            return "no_visible_station"
        if target >= REAL_ID:
            # Only one's own referee IDs are public to oneself. Enemy or ally IDs
            # get the same answer as an unseen handle.
            other = w.units.get(target)
            if not self.config["own_routes"] or not other or other.owner != u.owner:
                return "no_visible_station"
            return target, True, other.kind, other.pos, not other.builders_needed
        p = w.players[u.owner]
        dest = p.identities.get(target)
        if dest is None or dest not in p.visible:
            return "no_visible_station"
        contact = p.memory[dest]
        if not partner(w, u.owner, contact.owner):
            return "not_partner"
        if w.players[contact.owner].defeated:
            return "defeated_player"
        return dest, False, contact.kind, contact.pos, contact.finished

    def _home(self, w, u, station, dest):
        """Nearest own finished station of the trader's medium; ties by referee ID."""
        spec = w.spec(u)
        best = None
        for v in w.units.values():
            if v.owner != u.owner or v.kind != station or v.builders_needed or v.id == dest:
                continue
            rank = (separation(u, v, spec, w.spec(v)), v.id)
            if best is None or rank < best[0]:
                best = rank, v
        return best[1] if best else None

    # ----- per-tick movement ------------------------------------------------------

    def plan(self, w, u, moves):
        """Advance one trader by at most one phase change and one travel step."""
        self._ensure(w)
        if u.order.verb != "trade":
            return
        r = self.routes.get(u.id)
        if r is None or r["handle"] != u.order.target or r["owner"] != u.owner:
            if r is not None:
                self._drop(w, u, "routes_cancelled", "mismatch")
            u.assign(Order(u.id, "idle"))
            w.event("trade_ended", u.id, owner=u.owner, reason="no_route")
            return
        home = w.units.get(r["home"])
        if not home or home.owner != u.owner or home.builders_needed:
            self._end(w, u, "home_lost")
            return
        other = r["dest"] >> 32
        if not r["own"] and (w.players[other].defeated or not partner(w, u.owner, other)):
            # Public diplomatic facts, not the station's fate: forfeit and stop.
            self._end(w, u, "partner_lost")
            return
        if r["phase"] in ("home", "back"):
            if not self._at(w, u, home.pos, home.kind):
                self._go(w, u, home.pos, home.kind, moves)
                return
            if r["phase"] == "back":
                self._settle(w, u, r, home)
            r["phase"] = "out"
            u.path.clear()
            u.path_goal = ()
            turned = True
        else:
            turned = False
        seen = self._destination(w, u, r)
        if seen is None:
            self._end(w, u, "destination_lost")
            return
        pos, kind, visible = seen
        # One phase change per tick: loading always follows a separate tick.
        if not turned and visible and self._at(w, u, pos, kind):
            target = w.units.get(r["dest"])
            if target and target.owner == r["dest"] >> 32 and not target.builders_needed:
                r["anchor"] = [pos[0], pos[1]]
                r["span"] = hypot(home.x - pos[0], home.y - pos[1])
                r["cargo"] = self.route_value(r["span"], r["ship"])
                r["phase"] = "back"
                u.path.clear()
                u.path_goal = ()
                w.event("trade_loaded", u.id, owner=u.owner, target=r["handle"], value=r["cargo"])
                self._go(w, u, home.pos, home.kind, moves)
                return
        self._go(w, u, pos, kind, moves)

    def _destination(self, w, u, r):
        """Public knowledge of the destination: (pos, kind, visible), or None if known gone."""
        if r["own"]:
            v = w.units.get(r["dest"])
            if not v or v.owner != u.owner or v.builders_needed:
                return None
            return v.pos, v.kind, True
        p = w.players[u.owner]
        contact = p.memory.get(r["dest"])
        if contact is None:
            return None
        return contact.pos, contact.kind, r["dest"] in p.visible

    def _stop(self, w, u, kind):
        return REACH - .05 + w.spec(u).radius + w.rules.types[kind].footprint / 2

    def _at(self, w, u, pos, kind):
        station = w.rules.types[kind]
        probe = SimpleNamespace(x=pos[0], y=pos[1])
        return (separation(u, probe, w.spec(u), station) <= REACH + 1e-9
                or hypot(u.x - pos[0], u.y - pos[1]) <= self._stop(w, u, kind) + 1e-8)

    def _contact(self, w, u, kind):
        """Upper bound of the centre distance at which _at can hold."""
        half = w.rules.types[kind].footprint / 2
        return max(self._stop(w, u, kind), half * 2 ** .5 + REACH + w.spec(u).radius) + 1e-6

    def _go(self, w, u, pos, kind, moves):
        travel(w, u, pos, self._stop(w, u, kind), moves)

    def _settle(self, w, u, r, home):
        gold = r["cargo"]
        r["cargo"], r["anchor"], r["span"] = 0, None, None
        income = _bundle(GOLD, gold)
        if gold:
            self._transfer(w.players[u.owner], None, income)
            self._add(u.owner, "route_income", income)
        self._count(u.owner, "trips")
        w.event("trade_delivered", u.id, owner=u.owner, target=home.id, gold=gold)

    # ----- interruption and removal ----------------------------------------------

    def cancel(self, w, u):
        """Another command replaced the route. Undelivered goods are forfeited."""
        self._ensure(w)
        if u.id in self.routes:
            self._drop(w, u, "routes_cancelled", "cancelled")

    def on_death(self, w, u):
        """Clean up after ``u`` was removed from ``w.units``."""
        self._ensure(w, u)
        if u.id in self.routes:
            self._drop(w, u, "routes_ended", "trader_lost")
        c = self.config
        if u.kind not in (c["market"], c["dock"]):
            return
        # The owner always knows about its own stations. Routes to another
        # seat's station keep running on memory until the site is seen again.
        for uid, r in sorted(self.routes.items()):
            trader = w.units.get(uid)
            if trader and r["owner"] == u.owner and (r["home"] == u.id or (r["own"] and r["dest"] == u.id)):
                self._end(w, trader, "home_lost" if r["home"] == u.id else "destination_lost")

    def _drop(self, w, u, counter, reason):
        r = self.routes.pop(u.id)
        if r["cargo"]:
            self._add(r["owner"], "route_lost", _bundle(GOLD, r["cargo"]))
        self._count(r["owner"], counter)
        w.event("trade_ended", u.id, owner=r["owner"], reason=reason, lost=r["cargo"])

    def _end(self, w, u, reason):
        self._drop(w, u, "routes_ended", reason)
        u.assign(Order(u.id, "idle"))

    # ----- pricing and ledger -----------------------------------------------------

    def _buy_price(self, item):
        return self.prices[item]

    def _sell_price(self, item):
        # Paid at the lowered price: a buy followed by a sell retraces one rung
        # and the fee makes any closed cycle lose gold, including at the bounds.
        c = self.config
        after = max(c["price_min"], self.prices[item] - c["price_step"])
        return after * (100 - c["sell_fee"]) // 100

    def _deal(self, item, *, sell):
        """(gold, next price) of one lot."""
        c = self.config
        price, step, low, high = self.prices[item], c["price_step"], c["price_min"], c["price_max"]
        if (api := accelerator()) is not None:
            deal = api.market(sell, price, step, low, high, c["sell_fee"])
            if deal is not None:
                return deal
        if sell:
            return self._sell_price(item), max(low, price - step)
        return self._buy_price(item), min(high, price + step)

    @staticmethod
    def _taxed(net_request, amount, stock, rate):
        """(delivered, tax). A fixed lot includes the tax, a net request adds it."""
        if (api := accelerator()) is not None:
            taxed = api.tribute(net_request, amount, stock, rate)
            if taxed is not None:
                return taxed
        if net_request:
            return quote(amount, stock, rate)
        tax = (amount * rate + 99) // 100
        return amount - tax, tax

    @staticmethod
    def _transfer(p, out, into):
        api = accelerator()
        if api is not None:
            if out and api.post(p, kernels.DEBIT, "trade_out", out):
                out = None
            if into and api.post(p, kernels.CREDIT, "trade_in", into):
                into = None
        if out:
            for i, v in enumerate(out):
                p.stock[i] -= v
            p.log_cost("trade_out", out)
        if into:
            for i, v in enumerate(into):
                p.stock[i] += v
            p.log_cost("trade_in", into)

    def _add(self, player, name, vector):
        acc = self.metrics.setdefault(player, {}).setdefault(name, [0, 0, 0, 0])
        for i, v in enumerate(vector):
            acc[i] += v

    def _count(self, player, name):
        m = self.counts.setdefault(player, {})
        m[name] = m.get(name, 0) + 1
