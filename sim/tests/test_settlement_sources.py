"""Synthetic tests for source-aware gatherer slot estimation in sim.settlement."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import replace
import pickle
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.economy import audit
from sim.harvest import Harvest, default_config
from sim.match import Match, openings
from sim.model import View
from sim.run import run
from sim.session import Session
from sim.settlement import Decisions, Governor


def _harvest_cfg(caps: dict[str, dict[str, int]] | None = None, **patches) -> dict:
    cfg = default_config()
    for name, mapping in (caps or {}).items():
        cfg["sources"][name]["gatherer_capacities"] = dict(mapping)
    for name, patch in patches.items():
        if name in cfg["sources"]:
            cfg["sources"][name].update(patch)
        else:
            cfg["sources"][name] = dict(patch)
    return cfg


def _book_with_harvest(harvest_settings, *, workers_per_site=8, fishers_per_site=3, labor=None):
    book = openings()
    book["economy"]["workers_per_site"] = workers_per_site
    book["economy"]["fishers_per_site"] = fishers_per_site
    if labor is not None:
        book["labor"] = [list(row) for row in labor]
    if harvest_settings is not None:
        book["systems"] = {"harvest": harvest_settings}
    return book


class SettlementSourceSlotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def _base_world(
        self,
        *,
        harvest_settings=None,
        workers=6,
        fishers=0,
        water_y=None,
        stock=(0, 0, 0, 0),
        rules=None,
        worker_kind="villager",
    ):
        rules = rules or self.rules
        grid = Grid.plain(48, 36, water_y=water_y) if water_y else Grid.plain(48, 36)
        systems = {"harvest": harvest_settings} if harvest_settings is not None else None
        w = World(grid, [Slot(1, stock=stock, age=1, cap=100), Slot(2)], rules=rules, hz=2,
                  limit_s=300, systems=systems)
        home = (12, 12)
        w.spawn(1, "town_center", home)
        w.spawn(1, "house", (8, 12))
        w.spawn(1, "house", (8, 15))
        for i in range(workers):
            w.spawn(1, worker_kind, (10.5 + i * 0.7, 15.0))
        if water_y is not None:
            w.spawn(1, "dock", (12.5, water_y + 1.5))
            for i in range(fishers):
                w.spawn(1, "fishing_ship", (10.5 + i * 1.2, water_y + 3.5))
        return w, home

    def test_same_amount_different_source_capacities_and_spillover(self):
        cfg = _harvest_cfg({
            "hunt": {"villager": 20},
            "berry": {"villager": 5},
        })
        book = _book_with_harvest(cfg, workers_per_site=8, labor=[[50, 50, 0, 0]] * 4)
        w, home = self._base_world(harvest_settings=cfg, workers=8)
        n_hunt = w.resource("food", (14.5, 13.5), 40, source="hunt")
        n_berry = w.resource("food", (16.5, 13.5), 40, source="berry")
        n_plain = w.resource("food", (15.5, 11.5), 40)
        n_wood = w.resource("wood", (10.5, 8.5), 40, source="forest")

        bot = Governor(w.grid.rows, self.rules, book, "balanced", home, [(40, 12)], 100)
        view = w.observe(1)
        dec = Decisions(bot, view)
        h_hunt = w.resource_handle(1, n_hunt)
        h_berry = w.resource_handle(1, n_berry)
        h_plain = w.resource_handle(1, n_plain)
        h_wood = w.resource_handle(1, n_wood)

        # Identical 40 amount: hunt(cap 20)=2, berry(cap 5)=8, plain(default 10)=4, forest(default 10)=4.
        self.assertEqual(dec.slots[h_hunt], 2)
        self.assertEqual(dec.slots[h_berry], 8)
        self.assertEqual(dec.slots[h_plain], 4)
        self.assertEqual(dec.slots[h_wood], 4)

        # Ceiling boundary: 21/20 -> 2 trips, 20/20 -> 1 trip.
        w.nodes[n_hunt].amount = 21
        w._dirty = True
        self.assertEqual(Decisions(bot, w.observe(1)).slots[h_hunt], 2)
        w.nodes[n_hunt].amount = 20
        w._dirty = True
        self.assertEqual(Decisions(bot, w.observe(1)).slots[h_hunt], 1)

        # Spillover: 6 workers with 50/50 food/wood weights, only hunt(40 -> 2 slots) and forest(40 -> 4 slots).
        w2, home2 = self._base_world(harvest_settings=cfg, workers=6)
        nh2 = w2.resource("food", (14.5, 13.5), 40, source="hunt")
        nw2 = w2.resource("wood", (10.5, 8.5), 40, source="forest")
        bot2 = Governor(w2.grid.rows, self.rules, book, "balanced", home2, [(40, 12)], 100)
        orders = bot2(w2.observe(1))
        counts = Counter(o.target for o in orders if o.verb == "gather")
        self.assertEqual(counts[w2.resource_handle(1, nh2)], 2)
        self.assertEqual(counts[w2.resource_handle(1, nw2)], 4)
        self.assertFalse(any(why for _, _, why in w2.issue({1: orders})))

        # Recovery notices the reduced food slot count (2 instead of 4) and plans a farm when wood suffices.
        w3, home3 = self._base_world(harvest_settings=cfg, workers=6, stock=(0, 120, 0, 0))
        w3.spawn(1, "mill", (14.0, 9.0))
        w3.resource("food", (14.5, 13.5), 40, source="hunt")
        book3 = _book_with_harvest(cfg, workers_per_site=8, labor=[[100, 0, 0, 0]] * 4)
        bot3 = Governor(w3.grid.rows, self.rules, book3, "balanced", home3, [(40, 12)], 100)
        self.assertEqual(Decisions(bot3, w3.observe(1)).recovery(), "farm")

    def test_same_amount_different_worker_roles_land_water_and_custom_worker(self):
        # 1) Land villager vs water fishing_ship on equal 30 amount.
        cfg = _harvest_cfg({
            "hunt": {"villager": 15},
            "deep_fish": {"fishing_ship": 30},
            "shore_fish": {"villager": 5, "fishing_ship": 10},
        })
        book = _book_with_harvest(cfg, workers_per_site=8, fishers_per_site=4)
        w, home = self._base_world(harvest_settings=cfg, workers=5, fishers=5, water_y=20)
        n_hunt = w.resource("food", (14.5, 13.5), 30, source="hunt")
        n_deep = w.resource("food", (14.5, 23.5), 30, medium="water", source="deep_fish")
        n_shore = w.resource("food", (10.5, 22.5), 30, medium="water", source="shore_fish")

        bot = Governor(w.grid.rows, self.rules, book, "balanced", home, [(40, 12)], 100)
        view = w.observe(1)
        dec = Decisions(bot, view)
        h_hunt = w.resource_handle(1, n_hunt)
        h_deep = w.resource_handle(1, n_deep)
        h_shore = w.resource_handle(1, n_shore)

        # hunt(villager cap 15)=2; deep_fish(ship cap 30)=1; shore_fish uses ship cap 10 (not villager 5)=3.
        self.assertEqual(dec.slots[h_hunt], 2)
        self.assertEqual(dec.slots[h_deep], 1)
        self.assertEqual(dec.slots[h_shore], 3)

        orders = bot(view)
        assigned = Counter(o.target for o in orders if o.verb == "gather")
        fisher_ids = {u.id for u in view.own if u.kind == "fishing_ship"}
        self.assertEqual(assigned[h_hunt], 2)
        self.assertEqual(assigned[h_deep], 1)
        self.assertEqual(assigned[h_shore], 3)
        # Land workers are not assigned to water shore_fish; water slots stay scoped to fishers.
        self.assertTrue(all(o.actor in fisher_ids for o in orders if o.verb == "gather" and o.target == h_shore))
        self.assertFalse(any(why for _, _, why in w.issue({1: orders})))

        # 2) Same source & same amount (40), two different land worker roles (villager cap 20 vs porter cap 5).
        rules_data = self.rules.export()
        rules_data["types"]["porter"] = dict(rules_data["types"]["villager"], capacity=10)
        custom_rules = Rules.from_dict(rules_data)
        shared_cfg = _harvest_cfg(
            {"hunt": {"villager": 20, "porter": 5}},
            hunt={"gatherers": ["villager", "porter"]},
        )
        book_v = _book_with_harvest(shared_cfg, workers_per_site=8, labor=[[100, 0, 0, 0]] * 4)
        book_p = _book_with_harvest(shared_cfg, workers_per_site=8, labor=[[100, 0, 0, 0]] * 4)
        book_p["worker"] = "porter"

        wv, hv = self._base_world(harvest_settings=shared_cfg, workers=6, rules=custom_rules, worker_kind="villager")
        wp, hp = self._base_world(harvest_settings=shared_cfg, workers=6, rules=custom_rules, worker_kind="porter")
        nv = wv.resource("food", (14.5, 13.5), 40, source="hunt")
        np_ = wp.resource("food", (14.5, 13.5), 40, source="hunt")

        bot_v = Governor(wv.grid.rows, custom_rules, book_v, "balanced", hv, [(40, 12)], 100)
        bot_p = Governor(wp.grid.rows, custom_rules, book_p, "balanced", hp, [(40, 12)], 100)
        self.assertEqual(Decisions(bot_v, wv.observe(1)).slots[wv.resource_handle(1, nv)], 2)
        self.assertEqual(Decisions(bot_p, wp.observe(1)).slots[wp.resource_handle(1, np_)], 8)
        orders_v = bot_v(wv.observe(1))
        orders_p = bot_p(wp.observe(1))
        self.assertEqual(sum(o.verb == "gather" for o in orders_v), 2)
        self.assertEqual(sum(o.verb == "gather" for o in orders_p), 6)
        self.assertFalse(any(why for _, _, why in wv.issue({1: orders_v})))
        self.assertFalse(any(why for _, _, why in wp.issue({1: orders_p})))

    def test_tech_modified_unit_capacity_used_when_source_has_no_override(self):
        rules_data = self.rules.export()
        rules_data["techs"]["wheelbarrow"] = {
            "age": 1, "cost": [0, 0, 0, 0], "seconds": 1,
            "producer": "town_center",
            "effects": [{"targets": ["villager"], "add": {"capacity": 10}}],
        }
        custom_rules = Rules.from_dict(rules_data)
        cfg = _harvest_cfg({"hunt": {"villager": 5}})  # hunt overrides to 5; berry falls back to unit cap
        book = _book_with_harvest(cfg, workers_per_site=8, labor=[[100, 0, 0, 0]] * 4)

        w = World(Grid.plain(36, 28), [Slot(1, techs=("wheelbarrow",)), Slot(2)],
                  rules=custom_rules, hz=2, systems={"harvest": cfg})
        w.spawn(1, "town_center", (12, 12))
        n_berry = w.resource("food", (14.5, 13.5), 40, source="berry")
        n_hunt = w.resource("food", (15.5, 13.5), 40, source="hunt")
        bot = Governor(w.grid.rows, custom_rules, book, "balanced", (12, 12), [(30, 12)], 100)
        dec = Decisions(bot, w.observe(1))
        # Villager capacity is 10 + 10 = 20 -> berry gets 40/20 = 2 slots; hunt override stays 5 -> 8 slots.
        self.assertEqual(dec.slots[w.resource_handle(1, n_berry)], 2)
        self.assertEqual(dec.slots[w.resource_handle(1, n_hunt)], 8)

    def test_forbidden_sources_never_assigned_and_empty_gatherers_rejected(self):
        # Evidence: Harvest/SourceSpec forbids empty gatherers=[] so banning a role names another gatherer.
        bad_cfg = _harvest_cfg(forbidden={"kinds": ["food"], "medium": "land", "gatherers": []})
        self.assertRaises(ValueError, Harvest, bad_cfg)

        cfg = _harvest_cfg(
            reserved_food={"kinds": ["food"], "medium": "land", "gatherers": ["scout"]},
            shore_only={"kinds": ["food"], "medium": "water", "gatherers": ["villager"]},
            open_gold={"kinds": ["gold"], "medium": "land", "gatherers": None,
                       "gatherer_capacities": {"villager": 25}},
            locked_farm={"kinds": ["food"], "medium": "land", "gatherers": ["scout"]},
        )
        cfg_with_farm = {**cfg, "farm_sources": {"farm": "locked_farm"}}
        book = _book_with_harvest(cfg_with_farm, workers_per_site=8, fishers_per_site=3,
                                  labor=[[50, 0, 50, 0]] * 4)

        w, home = self._base_world(harvest_settings=cfg_with_farm, workers=5, fishers=3,
                                   water_y=20, stock=(0, 200, 0, 0))
        w.spawn(1, "mill", (15.0, 9.0))
        farm = w.spawn(1, "farm", (18.0, 12.0))
        n_bad_food = w.resource("food", (14.5, 12.5), 200, source="reserved_food")
        n_bad_water = w.resource("food", (14.5, 22.5), 200, medium="water", source="shore_only")
        n_open_gold = w.resource("gold", (10.5, 8.5), 50, source="open_gold")

        bot = Governor(w.grid.rows, self.rules, book, "balanced", home, [(40, 12)], 100)
        view = w.observe(1)
        dec = Decisions(bot, view)
        h_bad_food = w.resource_handle(1, n_bad_food)
        h_bad_water = w.resource_handle(1, n_bad_water)
        h_farm = w.resource_handle(1, w.units[farm].resource_id)
        h_gold = w.resource_handle(1, n_open_gold)

        self.assertNotIn(h_bad_food, dec.slots)
        self.assertNotIn(h_bad_water, dec.slots)
        self.assertNotIn(h_farm, dec.slots)
        self.assertEqual(dec.nodes["land", "food"], [])
        self.assertEqual(dec.nodes["water", "food"], [])
        self.assertEqual(dec.slots[h_gold], 2)  # 50 / 25 = 2 with gatherers=None
        self.assertIsNone(dec.recovery())  # locked_farm forbids villager

        orders = bot(view)
        gather_orders = [o for o in orders if o.verb == "gather"]
        self.assertEqual(len(gather_orders), 2)
        self.assertTrue(all(o.target == h_gold for o in gather_orders))
        self.assertFalse(any(why for _, _, why in w.issue({1: orders})))
        self.assertEqual(w.counts["rejected"], 0)

        # Synthetic SystemsView with incompatible kind/medium on source is also rejected safely.
        mismatched = replace(view, harvest_sources=((h_gold, "berry"),))  # gold node tagged as food-only berry
        self.assertNotIn(h_gold, Decisions(bot, mismatched).slots)

    def test_field_one_worker_and_policy_caps_preserved(self):
        cfg = _harvest_cfg({"farm": {"villager": 2}, "berry": {"villager": 2}, "deep_fish": {"fishing_ship": 2}})
        harvest_settings = {**cfg, "farm_sources": {"farm": "farm"}}
        book = _book_with_harvest(harvest_settings, workers_per_site=3, fishers_per_site=2,
                                  labor=[[100, 0, 0, 0]] * 4)
        w, home = self._base_world(harvest_settings=harvest_settings, workers=8, fishers=5, water_y=20)
        farm = w.spawn(1, "farm", (18.0, 12.0))
        n_berry = w.resource("food", (14.5, 11.5), 100, source="berry")
        n_fish = w.resource("food", (14.5, 22.5), 100, medium="water", source="deep_fish")

        bot = Governor(w.grid.rows, self.rules, book, "balanced", home, [(40, 12)], 100)
        view = w.observe(1)
        dec = Decisions(bot, view)
        h_farm = w.resource_handle(1, w.units[farm].resource_id)
        h_berry = w.resource_handle(1, n_berry)
        h_fish = w.resource_handle(1, n_fish)

        self.assertEqual(dec.slots[h_farm], 1)   # field remains 1 worker despite 175/2 trips
        self.assertEqual(dec.slots[h_berry], 3)  # capped by workers_per_site=3 despite 50 trips
        self.assertEqual(dec.slots[h_fish], 2)   # capped by fishers_per_site=2 despite 50 trips

        orders = bot(view)
        counts = Counter(o.target for o in orders if o.verb == "gather")
        self.assertEqual(counts[h_farm], 1)
        self.assertEqual(counts[h_berry], 3)
        self.assertEqual(counts[h_fish], 2)
        self.assertFalse(any(why for _, _, why in w.issue({1: orders})))

    def test_fog_of_war_stale_memory_and_multiseat_handle_isolation(self):
        cfg = _harvest_cfg(
            {"hunt": {"villager": 20}, "berry": {"villager": 5}},
            hunt={"prep_seconds": 0, "decay_start": "none", "decay_rate": 0},
        )
        book = _book_with_harvest(cfg, workers_per_site=8, labor=[[100, 0, 0, 0]] * 4)
        # Include misleading site_sources in book to prove Governor never peeks at book map hints.
        book["site_sources"] = ["hunt"] * len(book["sites"])

        grid = Grid.plain(56, 36)
        w = World(grid, [Slot(1), Slot(2)], rules=self.rules, hz=2, limit_s=300,
                  systems={"harvest": cfg})
        w.spawn(1, "town_center", (8, 12))
        w.spawn(2, "town_center", (46, 12))
        for i in range(6):
            w.spawn(1, "villager", (8.5 + i * 0.6, 15.0))
            w.spawn(2, "villager", (45.5 - i * 0.6, 15.0))

        # Seat 1 sees n1 (hunt, cap 20); Seat 2 sees n2 (berry, cap 5); each is hidden from the other.
        n1 = w.resource("food", (10.5, 13.5), 40, source="hunt")
        n2 = w.resource("food", (43.5, 13.5), 40, source="berry")
        n_plain = w.resource("food", (10.5, 10.5), 40)  # unregistered despite book["site_sources"]

        bot1 = Governor(grid.rows, self.rules, book, "balanced", (8, 12), [(46, 12)], 100)
        bot2 = Governor(grid.rows, self.rules, book, "balanced", (46, 12), [(8, 12)], 100)
        v1 = w.observe(1)
        v2 = w.observe(2)

        # Same seat-local handle -1 refers to different observed sources per seat.
        self.assertEqual(w.resource_handle(1, n1), -1)
        self.assertEqual(w.resource_handle(2, n2), -1)
        self.assertEqual(dict(v1.harvest_sources), {-1: "hunt"})
        self.assertEqual(dict(v2.harvest_sources), {-1: "berry"})

        d1 = Decisions(bot1, v1)
        d2 = Decisions(bot2, v2)
        self.assertEqual(d1.slots[-1], 2)   # hunt cap 20
        self.assertEqual(d1.slots[w.resource_handle(1, n_plain)], 4)  # unregistered -> default 10
        self.assertEqual(d2.slots[-1], 8)   # berry cap 5
        orders1 = bot1(v1)
        orders2 = bot2(v2)

        # Adding an unseen node in the fog does not change view or orders for Seat 1.
        w.resource("food", (30.5, 30.5), 200, source="berry")
        self.assertEqual(w.observe(1), v1)
        self.assertEqual(bot1(w.observe(1)), orders1)

        # Stale memory in fog: scout observes distant hunt (40 -> 2 slots), leaves sight,
        # live World stock drops to 10 -> observer still estimates 2 slots until re-scouted.
        scout = w.spawn(1, "scout", (24.0, 24.0))
        n_far = w.resource("food", (25.0, 24.0), 40, source="hunt")
        h_far = w.resource_handle(1, n_far)
        self.assertEqual(Decisions(bot1, w.observe(1)).slots[h_far], 2)

        w.units[scout].x, w.units[scout].y = 8.0, 8.0  # move scout out of sight of n_far
        w.nodes[n_far].amount = 10                   # unobserved depletion in fog
        w._dirty = True
        v1_fogged = w.observe(1)
        self.assertEqual(dict(v1_fogged.harvest_sources)[h_far], "hunt")
        self.assertEqual(Decisions(bot1, v1_fogged).slots[h_far], 2)  # must NOT peek at live 10

        w.units[scout].x, w.units[scout].y = 24.0, 24.0  # re-observe
        w._dirty = True
        self.assertEqual(Decisions(bot1, w.observe(1)).slots[h_far], 1)  # now sees 10 -> 1 slot

    def test_missing_sources_plain_book_and_fallback_compatibility(self):
        cfg = _harvest_cfg({"hunt": {"villager": 20}})

        # 1) Plain book (no systems) + plain World (View without harvest_sources) keeps exact legacy behavior.
        plain_book = openings()
        w_plain, home_p = self._base_world(harvest_settings=None, workers=6)
        n_p = w_plain.resource("food", (14.5, 13.5), 40)
        bot_plain = Governor(w_plain.grid.rows, self.rules, plain_book, "balanced", home_p, [(40, 12)], 100)
        v_plain = w_plain.observe(1)
        self.assertIs(type(v_plain), View)
        self.assertEqual(Decisions(bot_plain, v_plain).slots[w_plain.resource_handle(1, n_p)], 4)

        # 2) Plain book (or systems without harvest) with a SystemsView carrying harvest_sources falls back safely.
        w_sys, home_s = self._base_world(harvest_settings=cfg, workers=6)
        n_hunt = w_sys.resource("food", (14.5, 13.5), 40, source="hunt")
        n_unreg = w_sys.resource("food", (15.5, 11.5), 40)
        v_sys = w_sys.observe(1)
        h_hunt = w_sys.resource_handle(1, n_hunt)
        h_unreg = w_sys.resource_handle(1, n_unreg)

        for variant in (
            openings(),
            dict(openings(), systems=None),
            dict(openings(), systems={}),
            dict(openings(), systems={"exchange": {}}),
        ):
            bot = Governor(w_sys.grid.rows, self.rules, variant, "balanced", home_s, [(40, 12)], 100)
            self.assertEqual(Decisions(bot, v_sys).slots[h_hunt], 4)
            self.assertEqual(Decisions(bot, v_sys).slots[h_unreg], 4)

        # 3) Harvest-configured book with default None / {} / farm_sources-only uses default_config().
        for settings in (None, {}, {"farm_sources": {"farm": "farm"}}):
            b = dict(openings(), systems={"harvest": settings})
            bot = Governor(w_sys.grid.rows, self.rules, b, "balanced", home_s, [(40, 12)], 100)
            self.assertIn("hunt", bot.harvest_sources)
            self.assertEqual(Decisions(bot, v_sys).slots[h_hunt], 4)  # default_config has no capacity override

        # 4) Harvest-configured book with:
        #    (a) plain View (no harvest_sources attr),
        #    (b) unknown/missing source name in SystemsView.harvest_sources,
        #    (c) unregistered node alongside registered node.
        book_h = _book_with_harvest(cfg)
        bot_h = Governor(w_sys.grid.rows, self.rules, book_h, "balanced", home_s, [(40, 12)], 100)
        self.assertEqual(Decisions(bot_h, v_plain).slots[w_plain.resource_handle(1, n_p)], 4)
        self.assertEqual(Decisions(bot_h, v_sys).slots[h_hunt], 2)
        self.assertEqual(Decisions(bot_h, v_sys).slots[h_unreg], 4)
        v_unknown = replace(v_sys, harvest_sources=((h_hunt, "missing_source_name"),))
        self.assertEqual(Decisions(bot_h, v_unknown).slots[h_hunt], 4)

        # 5) Invalid systems / harvest config in book raises ValueError (never reads file paths).
        for bad in ("harvest", {"harvest": "sim/harvest.json"}, {"harvest": {"schema": "bad"}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Governor(w_sys.grid.rows, self.rules, dict(openings(), systems=bad),
                         "balanced", home_s, [(40, 12)], 100)

    def test_serialization_deepcopy_pickle_and_session_roundtrip(self):
        cfg = _harvest_cfg(
            {"hunt": {"villager": 20}, "berry": {"villager": 5}},
            hunt={"prep_seconds": 0.5, "decay_start": "after_prep", "decay_rate": 0.25},
        )
        book = _book_with_harvest({**cfg, "farm_sources": {"farm": "farm"}})
        book["site_sources"] = [
            "herd", "berry", "hunt",
            "forest", "forest", "forest",
            "gold_vein", "gold_vein", "stone_vein",
            "deep_fish", "deep_fish",
        ]
        book["site_variation"] = 0

        # 1) Governor deepcopy & pickle isolation (plus immunity to external book mutation).
        w, home = self._base_world(harvest_settings=cfg, workers=6)
        n_hunt = w.resource("food", (14.5, 13.5), 40, source="hunt")
        h_hunt = w.resource_handle(1, n_hunt)
        book_copy = deepcopy(book)
        bot = Governor(w.grid.rows, self.rules, book_copy, "balanced", home, [(40, 12)], 100)
        book_copy["systems"]["harvest"]["sources"]["hunt"]["gatherer_capacities"]["villager"] = 1

        bot_deep = deepcopy(bot)
        self.assertEqual(pickle.loads(pickle.dumps(bot.harvest_sources)), bot.harvest_sources)
        self.assertEqual(pickle.loads(pickle.dumps(bot.farm_sources)), bot.farm_sources)
        view = w.observe(1)
        expected_orders = bot(view)
        self.assertEqual(Decisions(bot_deep, view).slots[h_hunt], 2)
        self.assertEqual(bot_deep(view), expected_orders)

        # 2) Full Session match with native Governor controllers: dumps/loads/fork exact parity.
        match_cfg = Match(teams=(None, None), terrain="open", limit_s=120, hz=2, interval=3)
        session = Session.match(match_cfg, seed=7, book=book)
        for _ in range(10):
            session.step()
        blob = session.dumps()
        restored = Session.loads(blob, expected=session.checksum)
        forked = session.fork()
        self.assertEqual(restored.checksum, session.checksum)
        self.assertEqual(forked.checksum, session.checksum)
        for _ in range(10):
            session.step()
            restored.step()
            forked.step()
        self.assertEqual(restored.checksum, session.checksum)
        self.assertEqual(forked.checksum, session.checksum)
        self.assertEqual(session.referee_report()["events"].get("rejected", 0), 0)

        # End-to-end world run with audit clean.
        w_run, home_r = self._base_world(harvest_settings=cfg, workers=4, stock=(0, 120, 0, 0))
        w_run.resource("food", (14.5, 13.5), 40, source="hunt")
        bot_run = Governor(w_run.grid.rows, self.rules, book, "balanced", home_r, [(40, 12)], 100)
        run(w_run, {1: bot_run}, interval=2, until=40)
        self.assertEqual(w_run.counts["rejected"], 0)
        audit(w_run)

    def test_cross_medium_claim_isolation_and_shrinking_trips_release_surplus(self):
        cfg = _harvest_cfg({
            "hunt": {"villager": 20},
            "shore_fish": {"villager": 5, "fishing_ship": 15},
        })
        book = _book_with_harvest(cfg, workers_per_site=8, fishers_per_site=3, labor=[[100, 0, 0, 0]] * 4)
        w, home = self._base_world(harvest_settings=cfg, workers=2, fishers=2, water_y=20)
        v1, v2 = sorted(u.id for u in w.units.values() if u.owner == 1 and u.kind == "villager")
        n_hunt = w.resource("food", (14.5, 13.5), 15, source="hunt")
        n_shore = w.resource("food", (9.5, 20.5), 30, medium="water", source="shore_fish")
        h_hunt = w.resource_handle(1, n_hunt)
        h_shore = w.resource_handle(1, n_shore)

        # v1 carries cargo on hunt (15 left -> 1 slot); v2 has a manual zero-cargo order on shore_fish.
        # Land pass must keep v1's paid trip, release v2 from water shore_fish, and leave both shore_fish slots to fishers.
        w.issue({1: [Order(v1, "gather", h_hunt), Order(v2, "gather", h_shore)]})
        w.units[v1].cargo = 5
        w.units[v1].cargo_kind = "food"
        w._dirty = True

        bot = Governor(w.grid.rows, self.rules, book, "balanced", home, [(40, 12)], 100)
        orders = bot(w.observe(1))
        by_actor = {o.actor: o for o in orders}
        self.assertNotIn(v1, by_actor)
        self.assertEqual(by_actor[v2], Order(v2, "idle"))
        fish_orders = [o for o in orders if o.verb == "gather" and o.target == h_shore]
        self.assertEqual(len(fish_orders), 2)
        self.assertFalse(any(why for _, _, why in w.issue({1: orders})))


if __name__ == "__main__":
    unittest.main()
