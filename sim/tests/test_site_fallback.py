"""Opt-in wider placement search for blocked production sites. Policies receive only Views."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import patch

from sim import Rules
from sim.match import openings
from sim.model import Contact
from sim.run import run
from sim.session import Limits, ReplayError, Session
from sim.settlement import Decisions, Governor
from sim.tests.test_endgame import FOUND, camp, restricted

# With FOUND in place, the only free 3x3 pocket is four tiles beyond the normal search radius.
POCKET = (8.5, 21.5)
STOCK = (120, 210, 75, 0)


def fallback(extra=4, min_age=3, types=("workshop",)):
    return dict(extra=extra, min_age=min_age, types=list(types))


def scene(setting=None, *, blocked=True, siege_extra=0, **options):
    options = dict(dict(reserve=False, stock=STOCK, enemies=FOUND), **options)
    if blocked:
        options["terrain"] = restricted(True)
    w, bot = camp(extra=siege_extra, **options)
    book = deepcopy(bot.book)
    plan = book["plans"]["balanced"]
    # The third age repeats the fourth, so only the configured age gate can differ.
    plan["army"][2], plan["workers"][2] = plan["army"][3], plan["workers"][3]
    for column in ("labor", "develop"):
        book[column][2] = book[column][3]
    if setting is not None:
        book["economy"]["site_fallback"] = setting
    return w, Governor(bot.grid.rows, bot.rules, book, "balanced", bot.home, bot.opponents, bot.cap)


def decide(bot, view):
    """Return orders, the decision object and every (name, extra, point) placement search."""
    calls = []
    search = Decisions.site

    def record(self, name, center, extra=0):
        found = search(self, name, center, extra)
        calls.append((name, extra, found[0]))
        return found

    with patch.object(Decisions, "site", record):
        decision = Decisions(bot, view)
        orders = decision.orders()
    return orders, decision, calls


def searches(calls, name="workshop"):
    return [(extra, point) for kind, extra, point in calls if kind == name]


class SiteFallbackTests(unittest.TestCase):
    def test_default_never_widens_the_search(self):
        self.assertNotIn("site_fallback", openings()["economy"])
        w, bot = scene()
        self.assertIsNone(bot.site_fallback)
        _, _, calls = decide(bot, w.observe(3))
        self.assertEqual(searches(calls), [(0, None)])
        self.assertEqual({extra for _, extra, _ in calls}, {0})

    def test_first_success_needs_no_second_search(self):
        w, plain = scene(blocked=False)
        _, bot = scene(fallback(), blocked=False)
        view = w.observe(3)
        orders, _, calls = decide(bot, view)
        self.assertEqual(len(searches(calls)), 1)
        self.assertIsNotNone(searches(calls)[0][1])
        self.assertEqual((orders, calls), decide(plain, view)[::2])

    def test_blocked_type_is_retried_once_with_the_configured_radius(self):
        w, bot = scene(fallback())
        orders, _, calls = decide(bot, w.observe(3))
        self.assertEqual(searches(calls), [(0, None), (4, POCKET)])
        self.assertEqual({name for name, extra, _ in calls if extra}, {"workshop"})
        self.assertTrue([o for o in orders if o.verb in ("move", "build")])
        w, bot = scene(fallback(extra=3))
        self.assertEqual(searches(decide(bot, w.observe(3))[2]), [(0, None), (3, None)])

    def test_type_and_age_gate_the_retry(self):
        for age, setting, widened in (
            (3, fallback(min_age=3), True), (4, fallback(min_age=3), True),
            (3, fallback(min_age=4), False), (4, fallback(min_age=4), True),
            (4, fallback(types=["stable"]), False),
            (4, fallback(types=["stable", "workshop"]), True),
        ):
            with self.subTest(age=age, setting=setting):
                w, bot = scene(setting)
                _, _, calls = decide(bot, replace(w.observe(3), age=age))
                expected = [(0, None), (4, POCKET)] if widened else [(0, None)]
                self.assertEqual(searches(calls), expected)

    def test_siege_extra_and_fallback_share_one_retry_with_the_larger_radius(self):
        for siege_extra, setting, used in (
            (6, None, 6), (6, fallback(extra=4), 6), (4, fallback(extra=6), 6),
            (0, fallback(extra=4), 4), (6, fallback(types=["stable"]), 6),
            (3, fallback(min_age=4, extra=5), 5),
        ):
            with self.subTest(siege_extra=siege_extra, setting=setting):
                w, bot = scene(setting, siege_extra=siege_extra, reserve=True)
                _, decision, calls = decide(bot, w.observe(3))
                self.assertEqual(decision.siege.producer, "workshop")
                self.assertEqual(searches(calls), [(0, None), (used, POCKET)])
                self.assertFalse(decision.site_failed)
        # A failed retry still releases the siege reserve exactly as before.
        w, bot = scene(fallback(extra=2), siege_extra=3, reserve=True)
        orders, decision, calls = decide(bot, w.observe(3))
        self.assertEqual(searches(calls), [(0, None), (3, None)])
        self.assertTrue(decision.site_failed)
        self.assertIn("spearman", [o.item for o in orders])

    def test_retry_respects_danger_and_visibility(self):
        w, bot = scene(fallback())
        view = w.observe(3)
        contact = Contact(999, 9, "spearman", (3.5, 21.5), 45, view.tick, True)
        _, _, calls = decide(bot, replace(view, visible=(*view.visible, contact)))
        self.assertEqual(searches(calls), [(0, None), (4, None)])
        hidden, other = scene(fallback(), enemies=(*FOUND, ("spearman", POCKET)))
        unseen = hidden.observe(3)
        self.assertEqual({u.kind for u in unseen.visible}, {"barracks"})
        self.assertEqual(decide(other, unseen)[0], decide(bot, view)[0])

    def test_budget_is_not_relaxed(self):
        w, bot = scene(fallback(), stock=(120, 199, 75, 0))
        self.assertEqual(searches(decide(bot, w.observe(3))[2]), [])

    def test_book_name_follows_a_civilization_replacement(self):
        raw = Rules.load().export()
        raw["types"]["foundry"] = deepcopy(raw["types"]["workshop"])
        raw["civilizations"] = {"smiths": {"replacements": {"workshop": "foundry"}}}
        for listed in ("workshop", "foundry"):
            with self.subTest(listed=listed):
                w, bot = scene(fallback(types=[listed]), rules=Rules.from_dict(raw))
                _, _, calls = decide(bot, replace(w.observe(3), civ="smiths"))
                self.assertEqual(searches(calls, "foundry"), [(0, None), (4, POCKET)])
                self.assertEqual(searches(calls), [])

    def test_world_accepts_the_wider_site(self):
        built = []
        for setting in (None, fallback()):
            w, bot = scene(setting, stock=(0, 210, 0, 0))
            run(w, {3: bot}, interval=3, until=w.ticks(120))
            self.assertEqual(w.counts["rejected"], 0)
            built.append([u.pos for u in w.units.values() if u.kind == "workshop"])
        self.assertEqual(built, [[], [POCKET]])

    def test_invalid_settings_are_rejected(self):
        good = fallback()
        bad = [False, 0, [], "workshop", {}, dict(good, more=1)]
        bad += [{k: v for k, v in good.items() if k != key} for key in good]
        bad += [dict(good, extra=v) for v in (0, -1, True, 2.0, "4", None)]
        bad += [dict(good, min_age=v) for v in (0, 5, True, 3.0, "3", None)]
        bad += [dict(good, types=v) for v in (
            [], "workshop", ("workshop",), {"workshop": 1}, None, ["workshop"] * 2,
            ["missing"], ["villager"], ["forging"], [1], [None], [["workshop"]])]
        for setting in bad:
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                scene(setting)
        # An explicit null is a malformed setting, not an absent one.
        book = openings()
        book["economy"]["site_fallback"] = None
        _, bot = scene()
        with self.assertRaises(ValueError):
            Governor(bot.grid.rows, bot.rules, book, "balanced", bot.home, bot.opponents, bot.cap)


class SessionBudgetTests(unittest.TestCase):
    def start(self, economy, radius=20):
        book = openings()
        book["economy"] = economy
        return Session.match({"limit_s": 30}, book=book, limits=Limits(radius=radius))

    def test_radius_limit_is_inclusive_and_covers_both_settings(self):
        game = self.start(dict(site_fallback=fallback(extra=20), siege_site_extra=20))
        self.assertEqual(Session.loads(game.dumps(), limits=Limits(radius=20)).dumps(), game.dumps())
        with self.assertRaisesRegex(ReplayError, "search radius"):
            Session.loads(game.dumps(), limits=Limits(radius=19))
        for economy in (dict(site_fallback=fallback(extra=21)),
                        dict(site_fallback=fallback(extra=10**30)),
                        dict(site_fallback=fallback(extra=1), siege_site_extra=21)):
            with self.subTest(economy=economy), self.assertRaisesRegex(ReplayError, "search radius"):
                self.start(economy)

    def test_malformed_input_is_rejected(self):
        for economy in ([], None, dict(site_fallback=None), dict(site_fallback=[1]),
                        dict(site_fallback={}), dict(site_fallback=fallback(extra=True)),
                        dict(site_fallback=fallback(extra=0)),
                        dict(site_fallback=fallback(types=["missing"])),
                        dict(site_fallback=fallback(min_age=5)),
                        dict(site_fallback=dict(fallback(), more=1))):
            with self.subTest(economy=economy), self.assertRaises(ValueError):
                self.start(economy)


if __name__ == "__main__":
    unittest.main()
