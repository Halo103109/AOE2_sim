"""Ablations for the opt-in budget intervention. The policies receive only Views."""
from dataclasses import replace
import unittest

from sim.run import run
from sim import Grid, Rules, Slot, World
from sim.match import openings
from sim.settlement import Decisions, Governor

def camp(*, reserve=True, enemies=(), workers=2, force=6, cap=1, stock=(120, 120, 75, 0),
         timber=300, built=False, extra=6, rules=None, siege="ram", terrain=None):
    book = openings()
    book["upgrades"] = []
    book["labor"][-1] = [0, 100, 0, 0]
    book["economy"].update(siege_reserve=reserve, siege_site_extra=extra)
    book["tactics"]["siege_cap"] = cap
    plan = book["plans"]["balanced"]
    plan["workers"][-1] = 2
    plan["force"][-1] = force
    plan["army"][-1] = ["spearman", siege]
    rules = rules or Rules.load()
    grid = terrain or Grid.plain(64, 44)
    w = World(grid, [Slot(3, stock=stock, age=4, cap=5), Slot(9)],
              rules=rules, hz=2, trace=True, limit_s=700)
    home = (20, 18)
    w.spawn(3, "town_center", home)
    w.spawn(3, "barracks", (15.5, 16.5))
    if built:
        w.spawn(3, "workshop", (15.5, 21.5))
    for i in range(workers):
        w.spawn(3, "villager", (19 + i, 21))
    if timber:
        w.resource("wood", (23.5, 16.5), timber)
    for kind, point in enemies:
        w.spawn(9, kind, point)
    return w, Governor(grid.rows, rules, book, "balanced", home, [(52, 18)], 5)


FOUND = (("barracks", (27.5, 18.5)),)


def restricted(extra):
    cells = {(19, 21), (20, 21), (23, 16)}
    for x, y, width in [(18, 16, 4), (14, 15, 3), (26, 17, 3)]:
        cells.update((x+i, y+j) for i in range(width) for j in range(width))
    if extra:
        cells.update((x, 21) for x in range(8, 20))
        cells.update((x, y) for x in range(7, 10) for y in range(20, 23))
    return Grid(["".join("." if (x, y) in cells else "#" for x in range(40))
                 for y in range(32)])


class ReserveTests(unittest.TestCase):
    def test_no_contact_different_hidden_positions_do_not_change_intents(self):
        seen = []
        for enemies in ((), (("barracks", (41.5, 11.5)),), (("barracks", (54.5, 22.5)),)):
            w, bot = camp(enemies=enemies)
            v = w.observe(3)
            self.assertIsNone(Decisions(bot, v).siege)
            seen.append((v, bot(v)))
        self.assertEqual(seen[0], seen[1])
        self.assertEqual(seen[1], seen[2])
        self.assertIn("spearman", [o.item for o in seen[0][1]])

    def test_contact_uses_visible_or_remembered_producer_only(self):
        w, bot = camp(enemies=FOUND)
        v = w.observe(3)
        self.assertEqual(Decisions(bot, v).siege.name, "ram")
        remembered = replace(v, visible=(), memory=v.visible)
        self.assertEqual(Decisions(bot, remembered).siege.name, "ram")
        friendly = replace(v, allies=v.allies + (9,))
        self.assertIsNone(Decisions(bot, friendly).siege)
        enemy_house = replace(v, visible=(replace(v.visible[0], kind="house"),))
        self.assertIsNone(Decisions(bot, enemy_house).siege)

    def test_options_and_constraints(self):
        for kw in (dict(reserve=False), dict(cap=0), dict(force=0), dict(workers=0),
                   dict(timber=239), dict(stock=(120, 400, 74, 0)), dict(siege="militia")):
            with self.subTest(**kw):
                w, bot = camp(enemies=FOUND, **kw)
                self.assertIsNone(Decisions(bot, w.observe(3)).siege)
        for kw in (dict(reserve=1), dict(extra=True), dict(extra=-1)):
            with self.assertRaises(ValueError):
                camp(**kw)

    def test_no_available_builder_does_not_reserve_a_missing_workshop(self):
        w, bot = camp(enemies=FOUND)
        v = w.observe(3)
        own = tuple(replace(u, inside=v.own[0].id) if u.kind == "villager" else u for u in v.own)
        self.assertIsNone(Decisions(bot, replace(v, own=own)).siege)

    def test_queue_before_support_and_respect_pop_and_army_limit(self):
        for force, workers, expected in [(1, 2, ["ram"]), (3, 2, ["ram", "spearman"]),
                                          (4, 4, ["ram"])]:
            w, bot = camp(enemies=FOUND, built=True, workers=workers, force=force,
                          stock=(120, 500, 200, 0))
            orders = bot(w.observe(3))
            self.assertEqual([o.item for o in orders if o.verb == "train"], expected)
            w.issue({3: orders})
            self.assertEqual(w.counts["rejected"], 0)
            v = w.observe(3)
            self.assertIsNone(Decisions(bot, v).siege)
            if force == 1:
                self.assertFalse([o for o in bot(v) if o.verb == "train"])

    def test_one_paid_build_request_is_not_counted_twice(self):
        w, bot = camp(enemies=FOUND, stock=(120, 385, 75, 0))
        v = w.observe(3)
        site, _ = Decisions(bot, v).site("workshop", bot.home)
        units = tuple(replace(u, pos=(site[0] + 2, site[1])) if u.kind == "villager" else u
                      for u in v.own)
        d = Decisions(bot, replace(v, own=units))
        orders = d.orders()
        self.assertIn(("build", "workshop"), [(o.verb, o.item) for o in orders])
        self.assertIn(("train", "spearman"), [(o.verb, o.item) for o in orders])
        self.assertEqual(d.budget, [85, 0, 0, 0])

    def test_no_space_releases_budget_and_extra_radius_is_optional(self):
        for pocket, extra, blocked in ((False, 6, True), (True, 0, True), (True, 6, False)):
            w, bot = camp(enemies=FOUND, terrain=restricted(pocket), extra=extra,
                          stock=(120, 210, 75, 0))
            d = Decisions(bot, w.observe(3))
            orders = d.orders()
            self.assertEqual(d.site_failed, blocked)
            self.assertEqual(any(o.item == "spearman" for o in orders), blocked)

    def test_renamed_lower_price_siege_is_selected_from_current_plan(self):
        cfg = Rules.load().export()
        cfg["types"]["cart"] = dict(cfg["types"].pop("ram"), cost=[0, 120, 10, 0])
        w, bot = camp(enemies=FOUND, built=True, stock=(0, 120, 10, 0), timber=0,
                      siege="cart", rules=Rules.from_dict(cfg))
        self.assertEqual([o.item for o in bot(w.observe(3)) if o.verb == "train"], ["cart"])

    def test_economic_loop_prevents_unfunded_orders(self):
        for reserve in (False, True):
            w, bot = camp(enemies=FOUND, reserve=reserve)
            result = run(w, {3: bot}, interval=3)
            self.assertEqual(w.counts["rejected"], 0)
            self.assertEqual(result["players"]["3"]["produced"].get("ram", 0), int(reserve))


if __name__ == "__main__":
    unittest.main()
