"""Small public worlds in which every mobile type stands, moves and does its real deeds.

Stand-in data only. ``SCENES`` maps a name to a builder; orders are the only input of a run.
``python -B -m sim.tests.studio_roster --profiles DIR ...`` runs the ordinary Studio server,
where a match with one of ``SEEDS`` opens the scene of that name.
"""
from __future__ import annotations

from copy import deepcopy
import json
from io import BytesIO
from math import cos, pi, sin
from unittest.mock import patch

from sim import Grid, Order, Slot, World, converted
from sim.rules import Rules
from sim.studio.scenes import build
from sim.tests import studio_standin as standin

SEEDS = {730001: "parade", 730002: "fight", 730003: "economy", 730004: "service", 730005: "pace", 730006: "recall"}
LIMIT = 1200
STILL, LEG = 8, 3        # ticks of standing first, then ticks per heading
CEASE = 44               # tick at which every fighter is called off
RELICS = {"relics": [{"id": 7, "pos": [6.5, 30.5]}],
          "relic_rules": {"carriers": ["monk"], "depositories": ["monastery"], "required": 1, "hold_s": 600}}


class Script:
    """Orders by tick, as plain data. ``contact`` targets wait until the seat really sees them."""
    def __init__(self, world, seat, rows):
        self.world, self.seat, self.rows = world, seat, sorted(rows, key=lambda row: row[0])

    def __call__(self, view):
        w, later = self.world, []
        for row in self.rows:
            tick, uid, verb, more = row
            if tick > view.tick or uid not in w.units:
                later += [row] if uid in w.units else []
                continue
            more = dict(more)
            if "step" in more:
                (dx, dy), u = more.pop("step"), w.units[uid]
                more["point"] = u.x + dx, u.y + dy
            if "contact" in more:
                target = more.pop("contact")
                if target not in w.players[self.seat].visible:
                    later.append(row)
                    continue
                more["target"] = w.contact_id(self.seat, target)
            if "node" in more:
                more["target"] = w.resource_handle(self.seat, more.pop("node"))
            yield Order(uid, verb, **more)
        self.rows = later


class Stage:
    def __init__(self, rows, slots=None, extra=None, rules=None):
        self.profile = standin.profiles()["match"]
        systems = deepcopy(self.profile.options["systems"])
        systems.update(extra or {})
        self.w = World(Grid(rows), slots or [Slot(k, stock=(500,) * 4, age=4) for k in (1, 2)], seed=7,
                       rules=rules or self.profile.rules, hz=2, victory="sandbox", limit_s=LIMIT, systems=systems)
        self.ids, self.orders = {}, {k: [] for k in self.w.players}

    def put(self, role, owner, kind, x, y, **more):
        self.ids[role] = self.w.spawn(owner, kind, (x, y), **more)

    def node(self, role, *args, **more):
        self.ids[role] = self.w.resource(*args, **more)

    def order(self, tick, role, verb, target=None, **more):
        uid = self.ids[role]
        owner = self.w.units[uid].owner
        if target is not None:
            key = self.ids[target]
            unit = self.w.units.get(key)
            more["node" if unit is None else "target" if unit.owner == owner else "contact"] = key
        self.orders[owner].append((tick, uid, verb, more))

    def open(self, config=None):
        form = build(dict(dict(mode="match", seats=[{} for _ in self.w.players]), **(config or {})),
                     self.profile, scripts={})
        form.world = self.w
        form.controllers = {k: Script(self.w, k, rows) for k, rows in self.orders.items()}
        form.periods = {k: 1 for k in self.w.players}
        return form, self.ids


def roster(rules, test=lambda spec: True):
    return [name for name, spec in sorted(rules.types.items()) if not spec.footprint and test(spec)]


def parade():
    """Every mobile type stands, then walks one leg in each of the eight headings, then stands."""
    stage = Stage(["." * 46] * 26 + ["~" * 46] * 16)
    count = dict(land=0, water=0)
    for kind in roster(stage.w.rules):
        spec = stage.w.rules.types[kind]
        n = count[spec.medium]
        count[spec.medium] += 1
        stage.put(kind, 1, kind, 3.5 + 6 * (n % 7), (4.5 if spec.medium == "land" else 29.5) + 7 * (n // 7))
        for face in range(8):
            angle = face * pi / 4
            stage.order(STILL + LEG * face, kind, "move", step=(5 * cos(angle) * .5, 5 * sin(angle) * .5))
        stage.order(STILL + LEG * 8, kind, "idle")
    stage.put("witness", 2, "house", 44, 24)
    return stage


def fight():
    """Every type with a weapon attacks something that does not shoot back, then is called off."""
    stage = Stage(["." * 58] * 34 + ["~" * 58] * 20)
    count = dict(land=0, water=0)
    for kind in roster(stage.w.rules, lambda spec: spec.attack):
        spec = stage.w.rules.types[kind]
        land = spec.medium == "land"
        n = count[spec.medium]
        count[spec.medium] += 1
        x, y = 3.5 + 14 * (n % 4), (4 if land else 37) + 8 * (n // 4)
        stage.put(kind, 1, kind, x, y)
        gap = max(3., min(spec.reach + 1.5, spec.sight - 1.5))
        stage.put(kind + ":foe", 2, "house" if land else "transport", round(x + gap) + 1, y)
        stage.order(1, kind, "attack", kind + ":foe")
        stage.order(CEASE, kind, "idle")
    return stage


def economy():
    """Seat 1 has no place for wood until its camp is built. Seat 2 has everything, one man is shut in."""
    rows = [list("." * 60) for _ in range(40)]
    for y in range(30, 40):
        rows[y] = list("~" * 60)
    for x in range(44, 53):
        for y in (2, 10):
            rows[y][x] = "#"
    for y in range(2, 11):
        rows[y][44] = rows[y][52] = "#"
    stage = Stage(["".join(row) for row in rows])
    stage.node("oak", "wood", (10.5, 10.5), 400, source="forest")
    stage.put("cutter", 1, "villager", 9.5, 8.5)
    stage.put("mason", 1, "villager", 5.5, 5.5)
    stage.put("camp", 1, "lumber_camp", 6, 11, foundation=True)
    stage.order(0, "cutter", "gather", "oak")
    stage.order(90, "mason", "finish", "camp")

    stage.put("center", 2, "town_center", 32, 14)
    stage.node("elm", "wood", (49.5, 6.5), 400, source="forest")
    stage.put("prisoner", 2, "villager", 47.5, 6.5)
    stage.order(0, "prisoner", "gather", "elm")
    for role, resource, source, x, y in (
            ("forager", "food", "berry", 28.5, 9.5), ("hunter", "food", "hunt", 35.5, 9.5),
            ("miner", "gold", "gold_vein", 28.5, 19.5), ("quarrier", "stone", "stone_vein", 36.5, 19.5),
            ("angler", "food", "shore_fish", 40.5, 30.5)):
        medium = "water" if source == "shore_fish" else "land"
        stage.node(role + ":site", resource, (x, y), 400, source=source, medium=medium)
        stage.put(role, 2, "villager", x, y - 2.5)
        stage.order(0, role, "gather", role + ":site")
    stage.put("field", 2, "farm", 24, 14, foundation=True)
    stage.put("farmer", 2, "villager", 24, 11.4)
    stage.order(0, "farmer", "finish", "field")
    stage.put("hut", 2, "house", 40, 24, hp=300)
    stage.put("mender", 2, "villager", 37.5, 24.5)
    stage.order(0, "mender", "repair", "hut")
    stage.put("dock", 2, "dock", 30.5, 33.5)
    stage.node("shoal", "food", (40.5, 36.5), 400, medium="water", source="deep_fish")
    stage.put("boat", 2, "fishing_ship", 37.5, 36.5)
    stage.order(0, "boat", "gather", "shoal")
    return stage


def service():
    """Trade by land and water, a crossing, healing and a relic."""
    rows = ["." * 60] * 34 + ["~" * 60] * 14
    slots = [Slot(1, team=1, stock=(500,) * 4, age=4), Slot(2, team=1, stock=(500,) * 4, age=4)]
    stage = Stage(rows, slots, dict(objectives=RELICS))
    stage.put("market", 1, "market", 6, 6)
    stage.put("bazaar", 2, "market", 24, 6)
    stage.put("cart", 1, "trade_cart", 9.5, 6.5)
    stage.order(0, "cart", "trade", "bazaar")
    stage.put("dock", 1, "dock", 6.5, 40.5)
    stage.put("port", 2, "dock", 26.5, 40.5)
    stage.put("cog", 1, "trade_ship", 9.5, 40.5)
    stage.order(0, "cog", "trade", "port")
    stage.put("ferry", 1, "transport", 40.5, 34.6)
    stage.put("rider", 1, "knight", 40.5, 30.5)
    stage.put("guard", 1, "archer", 38.5, 31.5)
    for role in ("rider", "guard"):
        stage.order(0, role, "board", "ferry")
    stage.order(16, "ferry", "move", point=(50.5, 34.6))
    stage.order(40, "ferry", "unload", point=(50.5, 33.5))
    stage.put("healer", 1, "monk", 30.5, 16.5)
    stage.put("hurt", 1, "knight", 38.5, 16.5, hp=60)
    stage.order(1, "healer", "heal", "hurt")
    stage.put("abbey", 1, "monastery", 16.5, 30.5)
    stage.put("pilgrim", 1, "monk", 9.5, 30.5)
    stage.orders[1].append((0, stage.ids["pilgrim"], "take_relic", dict(target=7)))
    stage.order(14, "pilgrim", "store_relic", "abbey")
    return stage


def quick_rules():
    """The public rules, but archers send three arrows and a technology of 8 s halves their reload."""
    data = json.loads((standin.SIM / "standard.json").read_text(encoding="utf8"))
    data["label"] = "synthetic attack speed"
    data["types"]["archer"] = dict(data["types"].get("archer", {}), shots=3)
    data["techs"]["quick_draw"] = dict(producer="lumber_camp", age=1, seconds=8, cost=[0, 0, 0, 0],
                                              effects=[dict(targets=["archer"], multiply=dict(reload=.5))])
    return Rules.from_dict(data)


def pace(rules=None):
    """Two weapons of different speed, a shot called off, one between two shots, and a better axe."""
    stage = Stage(["." * 44] * 34, rules=rules)
    for role, kind, y in (("quick", "archer", 4), ("slow", "mangonel", 9), ("sentry", "archer", 14), ("kiter", "archer", 19)):
        stage.put(role, 1, kind, 6, y)
        stage.put(role + ":foe", 2, "house", 11, y)
        stage.order(1, role, "attack", role + ":foe")
    stage.order(2, "sentry", "idle")                # aims for one tick and never shoots
    stage.order(4, "kiter", "move", step=(-2, 0))   # shoots once, then walks
    stage.put("camp", 1, "lumber_camp", 22, 26)
    stage.put("forge", 1, "lumber_camp", 30, 26)
    stage.node("oak", "wood", (25.5, 25.5), 400, source="forest")
    stage.put("cutter", 1, "villager", 25.5, 27)
    stage.order(0, "cutter", "gather", "oak")
    stage.order(4, "camp", "research", item="double_bit_axe")
    if rules:
        stage.order(0, "forge", "research", item="quick_draw")
    return stage


def recall():
    """Between two pictures: an attack called off, one turned to another target, and new errands.

    Beside them one villager without a way to its stone, behind cliffs in the north-east."""
    rows = [["."] * 44 for _ in range(34)]
    for x, y in ((x, y) for x in range(34, 41) for y in range(2, 9) if x in (34, 40) or y in (2, 8)):
        rows[y][x] = "#"
    stage = Stage(["".join(row) for row in rows])
    stage.node("vein", "stone", (36.5, 5.5), 400, source="stone_vein")
    stage.put("stray", 1, "villager", 32.5, 5.5)
    stage.order(1, "stray", "gather", "vein")
    for role, y in (("quitter", 4), ("turner", 12), ("chaser", 22)):
        stage.put(role, 1, "archer", 6, y)
    stage.put("home", 2, "house", 11, 4)
    stage.put("barn", 2, "barracks", 10.5, 9.5)
    stage.put("shed", 2, "house", 11, 14)
    stage.order(7, "quitter", "attack", "home")     # aims at tick 8, on a picture
    stage.order(8, "quitter", "idle")               # and is called off at tick 9: nothing was shot
    stage.order(7, "turner", "attack", "barn")
    stage.order(9, "turner", "attack", "shed")
    stage.put("runner", 2, "scout", 11, 22)
    stage.order(5, "runner", "move", point=(16, 22))
    stage.order(6, "chaser", "attack", "runner")
    stage.put("camp", 1, "lumber_camp", 30, 26)
    stage.node("oak", "wood", (25.5, 25.5), 400, source="forest")
    stage.put("cutter", 1, "villager", 25.5, 27)
    stage.order(0, "cutter", "gather", "oak")
    stage.order(41, "cutter", "drop")
    stage.order(43, "cutter", "move", point=(20.5, 28.5))
    return stage


def recording(name, ticks, *, budget=None, rules=None, rows=None):
    """Play a scene through an ordinary saved recording. Beside it, what the engine says about it."""
    # Not above: battle.py copies the digests when it is imported, and the server below pins them first.
    from sim.studio.archive import Tape
    from sim.studio.activity import _burden
    from sim.studio.battle import Battle
    from sim.studio.inspection import details
    stage = pace(rules) if rules else SCENES[name]()
    form, ids = stage.open()
    options = {k: v for k, v in dict(budget=budget, rows=rows).items() if v is not None}
    with patch.dict(converted.TITLES, {stage.w.rules.fingerprint: standin.TITLE}):
        battle, stock, truth = Battle(form), [], []
        tape = Tape(battle, **options)

        def sampled(b):
            tape.capture(b)
            stock.append({role: [b.world.units[uid].cargo, b.world.units[uid].work] for role, uid in ids.items() if uid in b.world.units})
            seen = details(b.world)
            truth.append({role: dict(order=u.order.verb, carrying=_burden(b.world, u)[0], act=seen[u.owner, uid])
                          for role, uid in ids.items() if (u := b.world.units.get(uid)) and not u.inside})
        battle.advance(ticks, sampled=sampled)
        assert not battle.error, battle.error
        out = BytesIO()
        tape.write(battle, out)
    replay = json.loads(out.getvalue())
    return dict(ids=ids, events=[e for e in battle.world.events if e["event"] in (
        "fire", "delivery", "trade_loaded", "trade_delivered", "boarded", "unloaded", "relic_taken", "relic_stored", "heal", "death", "researched")],
        stock=stock, truth=truth, replay=replay, battle=battle, tape=tape)


SCENES = dict(parade=parade, fight=fight, economy=economy, service=service, pace=pace, recall=recall)


if __name__ == "__main__":
    import sys

    def opened(config, profile, **options):
        name = SEEDS.get(config.get("seed"))
        return SCENES[name]().open(config)[0] if name else build(config, profile, **options)

    print(standin.NOTICE, file=sys.stderr, flush=True)
    with standin.pinned(), patch("sim.studio.scenes.build", opened):
        # Import inside: these modules copy the digests and ``build`` when first imported.
        from sim.studio.__main__ import main
        main()
