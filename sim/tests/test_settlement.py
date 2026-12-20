"""Policy-level checks. Only setup and assertions have access to referee state."""
from collections import Counter
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.match import openings
from sim.run import run
from sim.settlement import Governor


def homestead(
    *, count=20, fields=3, remaining=175, wood=1200, timber=0, gold=0, mill=True, book=None, rules=None
):
    book = book or openings()
    rules = rules or Rules.load()
    grid = Grid.plain(64, 44)
    slot = Slot(3, stock=(0, wood, 0, 0), age=4, cap=100)
    w = World(grid, [slot, Slot(9)], rules=rules, hz=2, trace=True, limit_s=900)
    home = (20, 18)
    w.spawn(3, "town_center", home)
    w.spawn(3, "lumber_camp", (15, 16))
    if mill:
        w.spawn(3, "mill", (17, 13))
    w.spawn(3, "mining_camp", (26, 16))
    for i in range(4):
        w.spawn(3, "house", (12, 10 + 3 * i))
    for i in range(fields):
        field = w.spawn(3, book["field"], (18 + 3 * i, 23))
        w.nodes[w.units[field].resource_id].amount = remaining
    for i in range(count):
        w.spawn(3, "villager", (15.5 + i % 8, 20.5 + i // 8 * 0.5))
    if timber:
        w.resource("wood", (14.5, 18.5), timber)
    if gold:
        w.resource("gold", (26.5, 19.5), gold)
    return w, Governor(grid.rows, rules, book, "balanced", home, [(45, 18)], 100)


class SettlementTests(unittest.TestCase):
    def test_fill_distinct_fields_then_expand_before_they_run_out(self):
        w, bot = homestead()
        view = w.observe(3)
        fields = {u.resource_id for u in view.own if u.kind == "farm"}
        orders = bot(view)
        self.assertEqual(Counter(o.target for o in orders if o.verb == "gather"), Counter(fields))
        self.assertEqual(len({o.actor for o in orders}), len(orders))
        self.assertEqual(w.observe(3), view)
        self.assertEqual(orders, bot(view))
        result = run(w, {3: bot}, interval=3, until=100)
        self.assertGreater(result["players"]["3"]["built"]["farm"], 0)
        self.assertEqual(result["players"]["3"]["renewed"], {})
        self.assertFalse(w.counts["rejected"])
        amounts = {row[0]: row[3] for row in w.observe(3).resources}
        self.assertTrue(all(amounts[n] for n in fields))

    def test_wood_shortage_into_reseeding_and_new_fields(self):
        w, bot = homestead(remaining=0, wood=35, timber=500)
        first = bot(w.observe(3))
        self.assertEqual(len(first), bot.book["economy"]["workers_per_site"])
        kinds = {row[0]: row[1] for row in w.observe(3).resources}
        self.assertTrue(all(o.verb == "gather" and kinds[o.target] == "wood" for o in first))
        result = run(w, {3: bot}, interval=3, until=240)
        row = result["players"]["3"]
        self.assertEqual(row["renewed"], {"farm": 3})
        self.assertGreaterEqual(row["built"]["farm"], 1)
        self.assertGreater(row["totals"]["delivered"][0], 0)
        self.assertFalse(w.counts["rejected"])
        work = [
            e["verb"]
            for e in w.events
            if e["event"] == "accepted" and (e["verb"] == "renew" or e["item"] == "farm")
        ]
        self.assertEqual(work[:4], ["renew", "renew", "renew", "build"])

    def test_rebuild_lost_prerequisite_before_reseeding_even_without_a_wood_quota(self):
        book = openings()
        book["labor"][-1] = [80, 0, 20, 0]
        book["economy"]["recovery_woodcutters"] = 2
        w, bot = homestead(
            count=4, fields=1, remaining=0, wood=35, timber=500, gold=500, mill=False, book=book
        )
        first = bot(w.observe(3))
        kinds = {row[0]: row[1] for row in w.observe(3).resources}
        self.assertEqual(Counter(kinds[o.target] for o in first), {"wood": 2, "gold": 2})
        row = run(w, {3: bot}, interval=3, until=330)["players"]["3"]
        self.assertEqual(row["built"]["mill"], 1)
        self.assertEqual(row["renewed"], {"farm": 1})
        self.assertGreater(row["totals"]["delivered"][0], 0)
        self.assertFalse(w.counts["rejected"])

    def test_the_last_wood_packet_is_reserved_but_cannot_be_spent_early(self):
        w, bot = homestead(count=22, fields=1, remaining=0, wood=59, timber=1)
        target = next(n for n in w.observe(3).resources if n[1] == "wood")
        carrier = w.spawn(3, "villager", target[2])
        w.advance({3: [Order(carrier, "gather", target[0])]}, until=3)
        self.assertEqual(w.units[carrier].cargo, 1)
        self.assertFalse(bot(w.observe(3)))
        row = run(w, {3: bot}, interval=1, until=45)["players"]["3"]
        self.assertEqual(row["renewed"], {"farm": 1})
        self.assertEqual(row["totals"]["spent"][1], 60)
        self.assertFalse(w.counts["rejected"])

    def test_spent_field_claim_lasts_until_the_last_packet_is_deposited(self):
        w, bot = homestead(count=0, fields=1, remaining=2, wood=60)
        field = next(u for u in w.observe(3).own if u.kind == "farm")
        farmer = w.spawn(3, "villager", field.pos)
        w.spawn(3, "villager", (18, 22))
        w.advance({3: [Order(farmer, "gather", field.resource_id)]}, until=6.5)
        self.assertEqual(w.units[farmer].cargo, 2)
        self.assertEqual(w.nodes[w.units[field.id].resource_id].amount, 0)
        self.assertEqual(bot(w.observe(3)), [])
        result = run(w, {3: bot}, interval=0.5, until=50)
        self.assertEqual(result["players"]["3"]["renewed"], {"farm": 1})
        self.assertEqual(result["players"]["3"]["totals"]["delivered"][0], 2)
        self.assertFalse(w.counts["rejected"])
        first = next(e for e in w.events if e["event"] in ("delivery", "reseeding"))
        self.assertEqual(first["event"], "delivery")

    def test_same_batch_shelter_does_not_release_a_claim(self):
        book = openings()
        book["tactics"]["shelter"] = 1
        w, bot = homestead(count=0, fields=1, wood=0, book=book)
        farmer = w.spawn(3, "villager", (20, 20.5))
        other = w.spawn(3, "villager", (17, 22.5))
        target = next(u.resource_id for u in w.observe(3).own if u.kind == "farm")
        w.issue({3: [Order(farmer, "gather", target)]})
        w.spawn(9, "knight", (23, 18))
        orders = bot(w.observe(3))
        self.assertEqual([(o.actor, o.verb) for o in orders], [(farmer, "board")])
        w.issue({3: orders})
        self.assertIn(Order(other, "gather", target), bot(w.observe(3)))

    def test_interrupted_renewal_reassigns_a_builder_without_paying_again(self):
        w, bot = homestead(count=2, fields=1, remaining=0, wood=60)
        (initial,) = bot(w.observe(3))
        self.assertEqual(initial.verb, "renew")
        w.issue({3: [initial]})
        w.kill(w.units[initial.actor], 0)
        (next_order,) = bot(w.observe(3))
        self.assertEqual((next_order.verb, next_order.target), ("finish", initial.target))
        row = run(w, {3: bot}, interval=3, until=100)["players"]["3"]
        self.assertEqual(row["renewed"], {"farm": 1})
        self.assertEqual(row["totals"]["spent"][1], 60)
        self.assertFalse(w.counts["rejected"])

    def test_configurable_prices_yields_and_field_names(self):
        cfg = Rules.load().export()
        cfg["types"]["orchard"] = dict(cfg["types"].pop("farm"), seconds=2, cost=[0, 17, 0, 0])
        cfg["supplies"] = {"orchard": ["food", 7]}
        book = dict(openings(), field="orchard")
        w, bot = homestead(
            count=1, fields=1, remaining=0, wood=34, rules=Rules.from_dict(cfg), book=book
        )
        row = run(w, {3: bot}, interval=1, until=115)["players"]["3"]
        self.assertEqual(row["renewed"], {"orchard": 2})
        self.assertEqual(row["totals"]["spent"][1], 34)
        self.assertEqual(row["totals"]["delivered"][0], 14)
        self.assertFalse(bot(w.observe(3)))
        self.assertFalse(w.counts["rejected"])

    def test_limits_sticky_assignments_and_unknown_resources(self):
        book = openings()
        book["economy"]["workers_per_site"] = 2
        w, bot = homestead(count=6, fields=0, wood=0, timber=800, book=book)
        w.resource("wood", (21.5, 14.5), 700)
        view = w.observe(3)
        orders = bot(view)
        self.assertEqual(sorted(Counter(o.target for o in orders).values()), [2, 2])
        w.resource("wood", (60, 40), 900)
        self.assertEqual(w.observe(3), view)
        self.assertEqual(orders, bot(w.observe(3)))
        w.issue({3: orders})
        self.assertFalse(bot(w.observe(3)))
        self.assertFalse(w.counts["rejected"])

    def test_fisher_limits_and_inland_food_have_separate_assignments(self):
        book = openings()
        book["economy"]["fishers_per_site"] = 1
        rules = Rules.load()
        grid = Grid.plain(50, 48, water_y=20)
        w = World(grid, [Slot(3)], rules=rules)
        w.spawn(3, "town_center", (12, 12))
        w.spawn(3, "villager", (14, 16))
        w.spawn(3, "dock", (13.5, 21.5))
        for i in range(3):
            w.spawn(3, "fishing_ship", (13.5 + i, 24))
        resources = {
            w.resource("food", (12, 16), 200),
            w.resource("food", (12, 25), 200, medium="water"),
            w.resource("food", (16, 25), 200, medium="water"),
        }
        bot = Governor(grid.rows, rules, book, "balanced", (12, 12), [(45, 12)], 100)
        orders = bot(w.observe(3))
        self.assertEqual(Counter(o.target for o in orders if o.verb == "gather"), Counter(resources))
        self.assertFalse(any(why for _, _, why in w.issue({3: orders})))
        self.assertFalse(bot(w.observe(3)))

    def test_optional_settings_and_validation(self):
        book = openings()
        book.pop("economy")
        w, bot = homestead(book=book)
        self.assertTrue(bot(w.observe(3)))
        for key in ("workers_per_site", "fishers_per_site", "recovery_woodcutters"):
            for value in (False, 0, 1.5):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    homestead(book=dict(book, economy={key: value}))
