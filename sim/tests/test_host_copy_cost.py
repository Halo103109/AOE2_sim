"""A cheaper controller copy must stay as private as the generic one.

Tests never look at a clock. For before/after CPU times of one workload:
    python -m sim.tests.test_host_copy_cost [open] [coast] [landscape]
"""
import sys
from collections import deque
from contextlib import nullcontext
from copy import copy, deepcopy
from dataclasses import dataclass, fields, replace
from time import process_time
from types import MappingProxyType, SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from sim import model
from sim.exchange import Quote
from sim.map import Grid
from sim.match import Match, openings
from sim.model import Order, Own, View
from sim.per import host_controller
from sim.per.host_catalog import Catalog, private_copy
from sim.per.host_controller import HostController, deeply_immutable
from sim.per.host_inventory import QueryRoster
from sim.per.host_loader import Script
from sim.per.host_match import Schedule, ScriptMatch
from sim.per.host_vm import Machine
from sim.per.xs_syntax import Library
from sim.rules import Rules
from sim.tests.test_host_team_flow import NUMBERS, patrol

TABLES = ("objects", "techs", "lines", "classes", "ids", "frame_delays", "hero_flags", "blast",
          "constants", "civilizations", "unique", "resources", "research_gates", "base", "_class_ids")
# Tables copied by the previous hook without looking inside them.
FORMER = ("objects", "techs", "lines", "classes", "ids", "frame_delays", "hero_flags",
          "constants", "base", "_class_ids")


def index(units=40, resources=12):
    """Synthetic numbers only. No row comes from a game file."""
    rows = {str(i): dict(age=1+i % 4, available_in_rules=False, other_form_of=None)
            for i in range(10000, 10000+units)}
    return dict(
        schema="sim.catalog.index.v1", lines={}, units=rows,
        types={"militia": dict(id=74, class_id=6, frame_delay=3, hero_flags=0,
                               blast_radius100=50, blast_level=2)},
        techs={}, inventory_classes={k: int(k) % 70 for k in rows},
        civilizations={"britons": dict(visible_units=[10000], entries=[dict(id=10000, kind="unit")])},
        inventory_resources={str(i): dict(class_id=i % 70, category=10, speed100=0)
                             for i in range(20000, 20000+resources)})


def start(terrain="open", catalog=None, every=2):
    book = openings()
    book["systems"] = {"exchange": {}, "relations": {}, "aid": {}, "incoming": {}}
    if terrain == "landscape":
        book["landscape"] = {"forests": {"groves": 6}}
    config = Match(teams=(1, 2, 1, 2), spacing=36, terrain="coast" if terrain == "coast" else "open")
    return ScriptMatch(config, {p: patrol() for p in range(1, 5)}, numbers=NUMBERS, seed=5, book=book,
                       catalog=catalog, schedule=Schedule(every=every, auto_gather=True,
                                                          allow_approximate=True))


def history(game):
    """Full input log and per-seat rows, with the session and machine digests."""
    return game._game.dumps(), game.report()


def former_catalog(self, memo):
    other = object.__new__(type(self))
    memo[id(self)] = other
    for name in FORMER:
        table = getattr(self, name)
        memo[id(table)] = table.copy()
    other.__dict__ = deepcopy(self.__dict__, memo)
    return other


def former_controller(self, memo):
    other = object.__new__(type(self))
    memo[id(self)] = other
    memo[id(self.fired)] = self.fired
    if self._profile is not None:
        memo[id(self._profile)] = tuple(copy(part) for part in self._profile)
    other.__dict__ = deepcopy(self.__dict__, memo)
    return other


def former():
    """The hooks as they were before this change, for comparison only."""
    return patch.multiple(HostController, __deepcopy__=former_controller), \
        patch.multiple(Catalog, __deepcopy__=former_catalog)


# Objects whose own copy hook or type declares them shared, tested elsewhere.
SHARED = (Rules, Script, Library, QueryRoster, MappingProxyType)


def mutable_parts(root):
    """Every reachable mutable object: {id: (path, object)}."""
    found, seen, todo = {}, set(), [("", root)]
    while todo:
        path, item = todo.pop()
        if id(item) in seen or isinstance(item, (type, *SHARED)):
            continue
        seen.add(id(item))
        if isinstance(item, dict):
            found[id(item)] = path, item
            todo += [(f"{path}[{k!r}]", v) for k, v in item.items()] + [(f"{path} key", k) for k in item]
        elif isinstance(item, (list, set, deque, bytearray)):
            found[id(item)] = path, item
            todo += [(f"{path}[]", v) for v in item]
        elif isinstance(item, (tuple, frozenset)):
            todo += [(f"{path}[]", v) for v in item]
        elif hasattr(item, "__dict__") or hasattr(type(item), "__slots__"):
            params = getattr(type(item), "__dataclass_params__", None)
            if params is None or not params.frozen:
                found[id(item)] = path, item
            names = list(getattr(item, "__dict__", ()))
            for base in type(item).__mro__:
                slots = base.__dict__.get("__slots__", ())
                names += [slots] if isinstance(slots, str) else list(slots)
            if isinstance(item, Machine):   # compiled program, shared by the VM's own hook
                names = ["state"]
            elif isinstance(item, Grid):    # normalised terrain, shared by the Grid's own hook
                names = [n for n in names if n not in ("rows", "heights", "forest")]
            todo += [(f"{path}.{n}", getattr(item, n)) for n in names if hasattr(item, n)]
    return found


class CopyTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.game = start(catalog=Catalog(index=index()))
        cls.game.run(40)

    def setUp(self):
        self.ai = deepcopy(self.game._policy(1).ai)

    def assertPrivate(self, a, b):
        left, right = mutable_parts(a), mutable_parts(b)
        self.assertGreater(len(left), 100)
        self.assertEqual([left[k][0] for k in left.keys() & right.keys()], [])

    def test_no_mutable_object_is_reachable_from_two_copies(self):
        self.assertPrivate(self.ai, deepcopy(self.ai))
        # The walk itself must notice a shared row deep inside a table.
        other = deepcopy(self.ai)
        other.catalog.resources[20000] = self.ai.catalog.resources[20000]
        with self.assertRaises(AssertionError):
            self.assertPrivate(self.ai, other)

    def test_tables_equal_a_generic_copy_and_keep_their_order(self):
        catalog = self.ai.catalog
        other = deepcopy(catalog)
        self.assertEqual(vars(other).keys(), vars(catalog).keys())
        for name in TABLES:
            with self.subTest(name):
                self.assertEqual(repr(getattr(other, name)), repr(deepcopy(getattr(catalog, name))))
                self.assertIsNot(getattr(other, name), getattr(catalog, name))
        self.assertEqual({k for k, v in vars(catalog).items() if type(v) is dict}, set(TABLES))
        self.assertTrue(all(getattr(catalog, name) for name in TABLES if name != "research_gates"))
        self.assertIs(other.rules, catalog.rules)
        self.assertIs(other.inventory, catalog.inventory)

    def test_edits_inside_rows_do_not_cross_a_copy_in_either_direction(self):
        for name in TABLES:
            for value in ([1], {"x": [1]}, ([1],), {1}):
                with self.subTest(name, value=value):
                    source = deepcopy(self.ai)
                    getattr(source.catalog, name)["probe"] = value
                    for first, second in ((source, deepcopy(source)), (deepcopy(source), source)):
                        before = repr(getattr(second.catalog, name)["probe"])
                        row = getattr(first.catalog, name)["probe"]
                        row = row["x"] if type(row) is dict else row[0] if type(row) is tuple else row
                        (row.add if type(row) is set else row.append)(2)
                        self.assertEqual(repr(getattr(second.catalog, name)["probe"]), before)
        other = deepcopy(self.ai)
        other.catalog.resources[20000]["class_id"] = -1
        other.catalog.unique["briton"].clear()
        self.assertNotEqual(self.ai.catalog.resources[20000]["class_id"], -1)
        self.assertTrue(self.ai.catalog.unique["briton"])

    def test_profile_tables_are_private_even_with_a_foreign_value(self):
        types, techs = self.ai._profile[:2]
        other = deepcopy(self.ai)
        self.assertEqual(other._profile, self.ai._profile)
        self.assertIs(other._profile[0]["villager"], types["villager"])
        self.assertIs(other.support._profile is other._profile, self.ai.support._profile is self.ai._profile)
        for i, part in enumerate(self.ai._profile):
            if type(part) is dict:
                with self.subTest(i):
                    part["probe"] = [1]
                    child = deepcopy(self.ai)
                    child._profile[i]["probe"].append(2)
                    child._profile[i].pop("probe")
                    self.assertEqual(part.pop("probe"), [1])

    def test_nested_settings_are_private_and_the_plan_stays_an_alias(self):
        source = self.ai.support
        source.book["probe"] = {"deep": [{"er": [1]}], "tuple": ([1],)}
        source.config["probe"] = [1]
        other = deepcopy(self.ai).support
        self.assertIs(source.config, source.book["plans"][source.name])
        self.assertIs(other.config, other.book["plans"][other.name])
        self.assertEqual(repr(other.book), repr(source.book))
        before = repr(source.book)
        other.config["probe"].append(2)
        other.book["probe"]["deep"][0]["er"].append(2)
        other.book["probe"]["tuple"][0].append(2)
        other.book["economy"].clear()
        self.assertEqual(repr(source.book), before)

    def test_only_a_proven_observation_is_shared(self):
        view = self.ai.last_view
        self.assertTrue(view.own and view.quotes and view.relations is not None)
        self.assertIs(deepcopy(self.ai).last_view, view)

        @dataclass(frozen=True)
        class Annotated(View):
            pass

        noted = Annotated(*(getattr(view, f.name) for f in fields(View)))
        object.__setattr__(noted, "note", [1])
        own = view.own[0]
        quote = view.quotes[0]
        self.assertIs(type(quote), Quote)
        cases = {
            "list": replace(view, own=list(view.own)),
            "row": replace(view, resources=([1, 2],)),
            "order": replace(view, own=(replace(own, order=replace(own.order, point=[1, 2])),)),
            "queue": replace(view, own=(replace(own, queue=["villager"]),)),
            "quote": replace(view, quotes=(quote._replace(lot=[1]),)),
            "relations": replace(view, relations=SimpleNamespace(gates=[1])),
            "nested relations": replace(view, relations=replace(view.relations, gates=((1, True, [2]),))),
            "set": replace(view, techs=frozenset({(1, object())})),
            "subclass": noted,
        }
        for name, odd in cases.items():
            with self.subTest(name):
                self.assertFalse(deeply_immutable(odd))
                self.ai.last_view = odd
                other = deepcopy(self.ai)
                self.assertIsNot(other.last_view, odd)
                self.assertFalse({k: v for k, v in mutable_parts(odd).items()
                                  if k in mutable_parts(other.last_view)})
        self.ai.last_view = cases["queue"]
        deepcopy(self.ai).last_view.own[0].queue.append("scout")
        self.assertEqual(self.ai.last_view.own[0].queue, ["villager"])

    def test_every_current_observation_type_is_known_exactly(self):
        records = host_controller._RECORDS
        current = {k for k in vars(model).values()
                   if isinstance(k, type) and issubclass(k, (View, Own, Order, model.Contact))}
        self.assertGreater(len(current), 12)
        self.assertLessEqual(current, set(records))
        for kind in records:
            with self.subTest(kind.__name__):
                self.assertTrue(kind.__dataclass_params__.frozen)
                self.assertFalse(hasattr(kind, "__dict__") and "__dict__" in dir(object.__new__(kind)))
                # All storage of the type is inspected, inherited slots included.
                slots = {s for base in kind.__mro__ for s in base.__dict__.get("__slots__", ())}
                self.assertEqual(slots, {f.name for f in fields(kind)})
                probe = object.__new__(kind)
                for f in fields(kind):
                    object.__setattr__(probe, f.name, 0)
                self.assertTrue(deeply_immutable(probe))
                for f in fields(kind):
                    object.__setattr__(probe, f.name, [])
                    self.assertFalse(deeply_immutable(probe))
                    object.__setattr__(probe, f.name, 0)

    def test_plain_copy_keeps_aliases_cycles_and_unknown_types(self):
        class Marked(dict):
            pass

        row = {"n": [1]}
        source = {"a": row, "b": [row, (row,)], "c": Marked(x=[1]), "k": {(1, 2): row}, "d": {1}, "e": b"x"}
        source["self"] = source
        out = private_copy(source, {})
        self.assertIs(out["self"], out)
        self.assertIs(out["a"], out["b"][0])
        self.assertIs(out["a"], out["b"][1][0])
        self.assertIs(out["a"], out["k"][1, 2])
        self.assertIsNot(out["a"], row)
        self.assertIs(type(out["c"]), Marked)
        self.assertEqual(list(out), list(source))
        for key in "acd":
            self.assertEqual(out[key], source[key])
            self.assertIsNot(out[key], source[key])
        self.assertIsNot(out["c"]["x"], source["c"]["x"])
        done = {}
        self.assertIs(private_copy(row, {id(row): done}), done)


class MatchTests(TestCase):
    def test_same_match_with_the_former_hooks(self):
        for terrain, catalog in (("open", None), ("coast", index()), ("landscape", index())):
            with self.subTest(terrain):
                def play():
                    game = start(terrain, Catalog(index=catalog) if catalog else None)
                    game.run(12)
                    branch = game.fork()
                    branch.run(20)
                    game.run(20)
                    self.assertEqual(history(branch), history(game))
                    return history(game)
                now = play()
                one, two = former()
                with one, two:
                    self.assertEqual(play(), now)

    def test_edited_branch_leaves_the_parent_and_other_seats_alone(self):
        game, control = (start(catalog=Catalog(index=index())) for _ in range(2))
        game.run(10)
        control.run(10)
        branch = game.fork()
        seats = [g._policy(p).ai for g in (game, branch) for p in range(1, 5)]
        parts = [mutable_parts(ai) for ai in seats]
        for i, left in enumerate(parts):
            for right in parts[:i]:
                self.assertEqual([left[k][0] for k in left.keys() & right.keys()], [])
        self.spoil(branch._policy(1).ai)
        game.run(20)
        control.run(20)
        self.assertEqual(history(game), history(control))

    @staticmethod
    def spoil(ai):
        for name in TABLES:
            for row in getattr(ai.catalog, name).values():
                if type(row) is dict:
                    row.clear()
            getattr(ai.catalog, name).clear()
        ai.support.config.clear()
        for part in ai.support.book.values():
            if type(part) is dict:
                part.clear()
        for part in ai._profile:
            if type(part) is dict:
                part.clear()
        ai.goals.clear()

    def test_failed_step_discards_edits_made_by_an_earlier_seat(self):
        game, control = (start(catalog=Catalog(index=index()), every=1) for _ in range(2))
        game.run(4)
        control.run(4)
        before = history(game)
        scan, reached = HostController.__call__, []

        def broken(ai, view):
            orders = scan(ai, view)
            reached.append(ai.seat.owner)
            self.spoil(ai)
            if ai.seat.owner == 3:
                raise RuntimeError("late seat")
            return orders

        for _ in range(2):
            with patch.object(HostController, "__call__", broken):
                with self.assertRaisesRegex(RuntimeError, "late seat"):
                    game.step()
        self.assertEqual(reached, [1, 2, 3]*2)
        self.assertEqual(history(game), before)
        game.run(10)
        control.run(10)
        self.assertEqual(history(game), history(control))


def compare(terrain, catalog, ticks=60, rounds=4, copies=10):
    """Alternating samples of the same states: least CPU time, exact call counts."""
    opening = start(terrain, catalog)
    game = opening.fork()
    game.run(ticks)
    ai = game._policy(1).ai

    def copying():
        t = process_time()
        for _ in range(copies):
            deepcopy(ai)
        return (process_time()-t) / copies * 1e6

    def playing():
        run = opening.fork()
        t = process_time()
        run.run(ticks)
        return (process_time()-t) * 1e3

    def calls():
        """Python-level calls in one copy. Unlike time, independent of machine load."""
        count = [0]
        sys.setprofile(lambda frame, event, arg: count.__setitem__(0, count[0] + (event == "call")))
        try:
            deepcopy(ai)
        finally:
            sys.setprofile(None)
        return count[0]

    samples = {}
    for i in range(rounds):
        for old in ((True, False), (False, True))[i % 2]:
            one, two = former() if old else (nullcontext(), nullcontext())
            with one, two:
                for kind, measure in (("copy", copying), ("match", playing), ("calls", calls)):
                    samples.setdefault(kind, {True: [], False: []})[old].append(measure())
    return {kind: (min(both[True]), min(both[False])) for kind, both in samples.items()}


if __name__ == "__main__":
    print(sys.version.split()[0], "| old -> new: Python calls per copy, CPU us per copy, CPU ms per 60-tick match",
          flush=True)
    for ground in sys.argv[1:] or ("open", "coast", "landscape"):
        for title, rows in (("standard", None), ("index 600/150", index(600, 150))):
            result = compare(ground, Catalog(index=rows) if rows else None)
            print(f"{ground:9} {title:13}", *(
                f"| {result[k][0]:6.0f} -> {result[k][1]:6.0f} ({result[k][1]/result[k][0]-1:+.0%})"
                for k in ("calls", "copy", "match")), flush=True)
