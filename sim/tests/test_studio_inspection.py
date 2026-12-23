"""Referee details must describe recorded engine state and leave the world untouched."""
import json
import subprocess
import sys
from pathlib import Path
from random import Random
from types import MappingProxyType
from unittest import TestCase

from sim import Grid, Order, Rules, Slot, World
from sim.model import Contact
from sim.rules import Spec, Tech
from sim.studio.inspection import details

KEYS = {"windupTicks": int, "cooldownTicks": int, "aimPoint": list, "destination": list,
        "targetKind": str, "targetOwner": int, "action": str}
SOLDIER = dict(hp=100, speed=1., sight=12., radius=.25, attack=10, reach=5., reload=2., windup=.5)


def rules(**changes):
    return Rules.from_dict({
        "schema": "sim.rules.v1", "label": "synthetic-inspection", "techs": {},
        "types": {"soldier": {**SOLDIER, **changes},
                  "dummy": dict(hp=1000, speed=1., sight=2., radius=.25, attack=0, reach=0., reload=2.)}})


def frozen(value):
    """Complete private state, including caches, dirty flags, RNG and dictionary order."""
    if value is None or type(value) in (int, float, str, bool):
        return value
    if isinstance(value, (Spec, Tech, Order, Contact)):
        return value  # frozen and comparable: no need to unpack the whole rule book
    if isinstance(value, Rules):
        return "rules", id(value), value.fingerprint
    if isinstance(value, (dict, MappingProxyType)):
        return "dict", tuple((frozen(k), frozen(v)) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return type(value).__name__, tuple(map(frozen, value))
    if isinstance(value, (set, frozenset)):
        return "set", frozenset(map(frozen, value))
    if isinstance(value, Random):
        return "random", value.getstate()
    names = [n for c in type(value).__mro__ for n in getattr(c, "__slots__", ()) if hasattr(value, n)]
    names += getattr(value, "__dict__", ())
    if names and type(value).__module__.startswith("sim"):
        return type(value).__name__, tuple((n, frozen(getattr(value, n))) for n in names)
    return repr(value)


class InspectionTests(TestCase):
    def world(self, *, custom=None, hz=4, **kw):
        return World(Grid.plain(40, 24), [Slot(1), Slot(2)], hz=hz,
                     rules=custom or rules(), **kw)

    def order(self, w, owner, *orders):
        self.assertFalse([r for r in w.issue({owner: list(orders)}) if r[2]])

    def attack(self, w, owner, actor, target):
        self.order(w, owner, Order(actor, "attack", w.contact_id(owner, target)))

    def inspect(self, w):
        """Every inspection in this file also checks purity and the payload contract."""
        before = frozen(w)
        rows = details(w)
        self.assertEqual(frozen(w), before)
        self.assertEqual(set(rows), {(u.owner, u.id) for u in w.units.values()})
        private = set(w.units) | set(w.nodes)
        for row in rows.values():
            self.assertIn("action", row)
            for key, value in row.items():
                self.assertIs(type(value), KEYS[key])
                if type(value) is list:
                    self.assertEqual([type(v) for v in value], [float, float])
                elif type(value) is int:
                    self.assertNotIn(value, private)
            self.assertEqual(json.loads(json.dumps(row, allow_nan=False)), row)
        return rows

    def test_clocks_predict_every_actual_shot(self):
        for systems in (None, {"timing": {}}):
            with self.subTest(systems=systems):
                w = self.world(systems=systems)
                a, b = w.spawn(1, "soldier", (10, 10)), w.spawn(2, "dummy", (14, 10))
                self.attack(w, 1, a, b)
                self.assertEqual(self.inspect(w)[1, a], {
                    "action": "attack", "targetKind": "dummy", "targetOwner": 2,
                    "aimPoint": [14., 10.]})
                predicted, both = set(), False
                for _ in range(30):
                    w.step()
                    row = self.inspect(w)[1, a]
                    self.assertEqual(row["action"], "attack")
                    self.assertNotIn("destination", row)
                    wait = max(row.get("windupTicks", 0), row.get("cooldownTicks", 0))
                    both |= "windupTicks" in row and "cooldownTicks" in row
                    if wait:
                        predicted.add(w.tick + wait)
                fired = {e["tick"] for e in w.events if e["event"] == "fire"}
                self.assertGreaterEqual(len(fired), 3)
                self.assertEqual({t for t in predicted if t <= w.tick}, fired)
                self.assertTrue(both)

    def test_pursuit_then_attack(self):
        w = self.world()
        a, b = w.spawn(1, "soldier", (5, 10)), w.spawn(2, "dummy", (13, 10))
        self.attack(w, 1, a, b)
        w.step()
        row = self.inspect(w)[1, a]
        self.assertEqual((row["action"], row["aimPoint"]), ("pursue", [13., 10.]))
        self.assertTrue(w.units[a].x < row["destination"][0] < 13)
        self.assertNotIn("windupTicks", row)
        while not any(e["event"] == "fire" for e in w.events):
            w.step()
        self.assertEqual(self.inspect(w)[1, a]["action"], "attack")

    def test_purity_check_detects_a_lazy_cache_and_a_sight_refresh(self):
        w = self.world(systems={"auras": {"effects": [
            {"name": "pace", "source": "soldier", "targets": ["soldier"], "radius": 5, "speed": 1.5}]}})
        a = w.spawn(1, "soldier", (10, 10))
        before = frozen(w)
        w.spec(w.units[a])
        cached = frozen(w)
        self.assertNotEqual(cached, before)
        w.observe(1)
        self.assertNotEqual(frozen(w), cached)

    def test_minimum_range(self):
        w = self.world(custom=rules(minimum=3.))
        a, b = w.spawn(1, "soldier", (10, 10)), w.spawn(2, "dummy", (11, 10))
        self.attack(w, 1, a, b)
        w.step()
        row = self.inspect(w)[1, a]
        self.assertEqual(row["action"], "back_off")
        self.assertLess(row["destination"][0], w.units[a].x)

    def test_autonomous_target_of_guard_and_assault(self):
        for verb, point in (("guard", None), ("assault", (30, 10))):
            with self.subTest(verb=verb):
                w = self.world()
                a = w.spawn(1, "soldier", (10, 10))
                b = w.spawn(2, "dummy", (14, 10), hp=5)
                self.order(w, 1, Order(a, verb, point=point))
                w.step()
                row = self.inspect(w)[1, a]
                self.assertEqual((row["action"], row["targetKind"]), ("attack", "dummy"))
                while b in w.units:
                    w.step()
                row = self.inspect(w)[1, a]
                self.assertGreater(row.pop("cooldownTicks"), 0)
                expected = {"action": verb}
                if point:
                    expected["destination"] = [30., 10.]
                self.assertEqual(row, expected)

    def test_movement_and_arrival(self):
        w = self.world()
        a = w.spawn(1, "soldier", (10, 10))
        self.assertEqual(self.inspect(w)[1, a], {"action": "idle"})
        self.order(w, 1, Order(a, "move", point=(12, 10)))
        expected = {"action": "move", "destination": [12., 10.]}
        self.assertEqual(self.inspect(w)[1, a], expected)
        w.step()
        self.assertEqual(self.inspect(w)[1, a], expected)
        while w.units[a].order.verb == "move":
            w.step()
        self.assertEqual(self.inspect(w)[1, a], {"action": "idle"})

    def test_dead_target_leaves_no_ghost(self):
        w = self.world()
        a, b = w.spawn(1, "soldier", (10, 10)), w.spawn(2, "dummy", (14, 10), hp=5)
        self.attack(w, 1, a, b)
        while b in w.units:
            w.step()
        self.assertEqual(w.units[a].aiming, b)  # the engine has not replanned yet
        for refresh in (False, True):
            if refresh:
                w.observe(1)
            rows = self.inspect(w)
            self.assertNotIn((2, b), rows)
            row = rows[1, a]
            self.assertGreater(row.pop("cooldownTicks"), 0)
            self.assertEqual(row, {"action": "idle"})

    def test_target_out_of_sight_is_only_a_last_seen_position(self):
        w = self.world(custom=rules(sight=6., reach=1.))
        a, b = w.spawn(1, "soldier", (10, 10)), w.spawn(2, "dummy", (25, 10))
        spotter = w.spawn(1, "soldier", (21, 10))
        self.attack(w, 1, a, b)
        self.assertEqual(self.inspect(w)[1, a]["aimPoint"], [25., 10.])
        self.order(w, 1, Order(spotter, "retire"))
        self.order(w, 2, Order(b, "move", point=(38, 10)))
        for _ in range(4):
            w.step()
            w.observe(1)
            x = w.units[a].x
            self.assertEqual(self.inspect(w)[1, a],
                             {"action": "search", "destination": [25., 10.]})
        w.step()
        self.assertGreater(w.units[a].x, x)
        self.assertNotEqual(w.units[b].pos, (25, 10))

    def test_owner_and_id_are_both_kept(self):
        w = self.world()
        ids = [(p, w.spawn(p, "soldier", (x, 10))) for p, x in ((1, 5), (1, 8), (2, 30), (2, 33))]
        self.order(w, 1, Order(ids[0][1], "move", point=(5, 15)))
        self.order(w, 2, Order(ids[2][1], "move", point=(30, 5)))
        rows = self.inspect(w)
        self.assertEqual(set(rows), set(ids))
        self.assertEqual(rows[ids[0]]["destination"], [5., 15.])
        self.assertEqual(rows[ids[2]]["destination"], [30., 5.])
        for p in (1, 2):
            self.assertEqual({(p, u.id) for u in w.observe(p).own}, {k for k in rows if k[0] == p})

    def test_gathering_trip(self):
        w = self.world(custom=Rules.load())
        w.spawn(1, "town_center", (10, 10))
        a = w.spawn(1, "villager", (14, 10))
        site = w.resource("wood", (17.5, 10.5), 500)
        self.order(w, 1, Order(a, "gather", w.resource_handle(1, site)))
        seen = []
        for _ in range(400):
            w.step()
            row = self.inspect(w)[1, a]
            if not seen or seen[-1] != row["action"]:
                seen.append(row["action"])
            if row["action"] in ("approach", "gather"):
                self.assertEqual((row["targetKind"], row["aimPoint"]), ("wood", [17.5, 10.5]))
                self.assertNotIn("targetOwner", row)
            if row["action"] != "deliver":
                self.assertEqual("destination" in row, row["action"] == "approach")
            if seen[-3:] == ["gather", "deliver", "approach"]:
                break
        self.assertEqual(seen, ["approach", "gather", "deliver", "approach"])
        w.nodes[site].amount = 0
        self.assertNotIn("targetKind", self.inspect(w)[1, a])

    def test_farm_has_an_owner(self):
        w = self.world(custom=Rules.load())
        farm = w.spawn(1, "farm", (10, 10))
        a = w.spawn(1, "villager", (10, 10))
        self.order(w, 1, Order(a, "gather", w.resource_handle(1, w.units[farm].resource_id)))
        w.step()
        self.assertEqual(self.inspect(w)[1, a], {
            "action": "gather", "targetKind": "food", "targetOwner": 1, "aimPoint": [10., 10.]})

    def test_construction_and_passengers(self):
        w = World(Grid.plain(40, 24), [Slot(1, stock=(0, 500, 0, 500)), Slot(2)])
        a = w.spawn(1, "villager", (10, 10))
        self.order(w, 1, Order(a, "build", item="house", point=(14, 10)))
        w.step()
        rows = self.inspect(w)
        site = next(u for u in w.units.values() if u.kind == "house")
        self.assertEqual(rows[1, site.id], {"action": "foundation"})
        self.assertEqual((rows[1, a]["action"], rows[1, a]["targetKind"]), ("approach", "house"))
        while not any(row["action"] == "build" for row in rows.values()):
            w.step()
            rows = self.inspect(w)
        self.assertNotIn("destination", rows[1, a])
        center = w.spawn(1, "town_center", (22, 10))
        self.order(w, 1, Order(a, "board", center))
        w.step()
        self.assertEqual(self.inspect(w)[1, a]["targetKind"], "town_center")
        while not w.units[a].inside:
            w.step()
        self.assertEqual(self.inspect(w)[1, a], {"action": "garrisoned"})

    def test_patrol_and_healing(self):
        w = self.world(systems={"posture": {}, "battlefield": {
            "healers": {"dummy": {"rate": 1, "range": 2}}}})
        a = w.spawn(1, "soldier", (10, 10), hp=50)
        medic = w.spawn(1, "dummy", (15, 10))
        self.order(w, 1, Order(a, "patrol", point=(10, 12)), Order(medic, "heal", a))
        rows = self.inspect(w)
        self.assertEqual(rows[1, a], {"action": "patrol", "destination": [10., 12.]})
        self.assertEqual((rows[1, medic]["action"], rows[1, medic]["targetKind"]),
                         ("approach", "soldier"))
        while not any(e["event"] == "patrol_turn" for e in w.events):
            w.step()
        self.assertEqual(self.inspect(w)[1, a]["destination"], [10., 10.])

    def test_inspection_changes_no_later_tick_or_observation(self):
        aura = {"effects": [{"name": "pace", "source": "soldier", "targets": ["soldier"],
                             "radius": 5, "speed": 1.5, "include_self": True}]}
        for systems in (None, {"auras": aura}):
            with self.subTest(systems=systems):
                w = self.world(systems=systems)
                a = w.spawn(1, "soldier", (8, 10))
                b = w.spawn(2, "soldier", (18, 10))
                self.attack(w, 1, a, b)
                self.order(w, 2, Order(b, "assault", point=(5, 10)))
                clone = w.fork()
                for _ in range(40):
                    if w.outcome is None and a in w.units and b in w.units:
                        row = self.inspect(w)[1, a]
                        row.clear()  # payloads must not alias engine state
                    w.step()
                    clone.step()
                self.assertEqual([w.observe(p) for p in (1, 2)], [clone.observe(p) for p in (1, 2)])
                self.assertEqual(w.events, clone.events)
                self.assertEqual(w.checksum(), clone.checksum())

    def test_import_needs_no_viewer_or_session(self):
        code = ("import sys; import sim; base=set(sys.modules); import sim.studio.inspection; "
                "print(sorted(m for m in set(sys.modules)-base if m.startswith('sim.')))")
        out = subprocess.run([sys.executable, "-B", "-E", "-S", "-c", code], check=True, text=True,
                             capture_output=True, cwd=Path(__file__).resolve().parents[2]).stdout
        self.assertEqual(out.strip(), "['sim.studio', 'sim.studio.inspection']")
