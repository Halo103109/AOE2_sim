"""When things happened, between the pictures of a match. Synthetic and public data only."""
from __future__ import annotations

from collections import Counter
import json
import os
from unittest.mock import patch
import unittest

from sim.native import unified
from sim.native.unified_check import mixed
from sim.studio import film
from sim.studio.activity import BEATS, MOMENTS
from sim.studio.archive import Tape
from sim.studio.battle import Battle
from sim.studio.branch import _CLASSES, freeze, restore
from sim.studio.film import Film
from sim.studio.room import Room
from sim.studio.server import metadata_for
from sim.tests import studio_standin as standin
from sim.tests.studio_roster import SCENES, Script, pace, quick_rules, recording

THIN = 12000
LIBRARY = os.environ.get("SIM_NATIVE_LIBRARY")


def rows(actions, uid):
    return [row for row in actions["acts"] if row[1] == uid]


def told(actions, tick):
    """What the rows say about each unit at a tick: the page's rule, in Python."""
    out = {}
    for row in actions.get("base", []) + actions["acts"]:
        if row[0] <= tick:
            out[row[1]] = row + [None] * (12 - len(row))
    return out


class Pinned(unittest.TestCase):
    def setUp(self):
        self.enterContext(standin.pinned())


class Match(Pinned):
    """2 ticks a second, archers with three arrows, a technology that takes effect at tick 16."""
    @classmethod
    def setUpClass(cls):
        with standin.pinned():
            cls.usual = recording("pace", 60, rules=quick_rules())
            cls.thin = recording("pace", 60, rules=quick_rules(), budget=THIN)
        cls.ids, cls.replay, cls.actions = cls.thin["ids"], cls.thin["replay"], cls.thin["replay"]["actions"]

    def fired(self, role):
        return [e["tick"] for e in self.thin["events"] if e["event"] == "fire" and e["actor"] == self.ids[role]]

    def test_every_shot_survives_the_thinning_of_the_pictures(self):
        self.assertEqual([f["tick"] for f in self.usual["replay"]["frames"]], list(range(0, 61, 4)))
        self.assertLessEqual(len(self.replay["frames"]), 3)
        self.assertEqual(self.usual["replay"]["actions"], self.actions)
        for role in ("quick", "slow", "kiter", "sentry"):
            with self.subTest(role=role):
                strikes = [row[0] for row in rows(self.actions, self.ids[role]) if row[3] == "strike"]
                self.assertEqual(strikes, self.fired(role))
        self.assertEqual((len(self.fired("kiter")), self.fired("sentry")), (1, []))
        # Three arrows are one shot, and the pictures alone would have lost most of them.
        self.assertEqual({e["shots"] for e in self.thin["events"] if e["event"] == "fire" and e["actor"] == self.ids["quick"]}, {3})
        kept = sum(f["tick"] in self.fired("quick") for f in self.replay["frames"])
        self.assertLess(kept, len(self.fired("quick")) / 4)

    def test_the_interval_follows_the_technology(self):
        done, = [e["tick"] for e in self.thin["events"] if e["event"] == "researched" and e["item"] == "quick_draw"]
        fired = self.fired("quick")
        gaps = [(a, b - a) for a, b in zip(fired, fired[1:])]
        self.assertEqual(done, 16)
        self.assertEqual({gap for tick, gap in gaps if tick + 4 <= done}, {4})
        self.assertEqual({gap for tick, gap in gaps if tick > done}, {2})
        self.assertEqual({b - a for a, b in zip(self.fired("slow"), self.fired("slow")[1:])}, {12})
        ready = {row[0]: row[6] for row in rows(self.actions, self.ids["quick"]) if row[3] == "strike"}
        for a, b in zip(fired, fired[1:]):
            self.assertEqual(ready[a], b)

    def test_a_wind_up_names_its_own_ticks_and_one_that_is_broken_off_has_no_shot(self):
        aims = [row for row in rows(self.actions, self.ids["sentry"]) if row[3] == "aim"]
        self.assertEqual(len(aims), 1)
        self.assertEqual([row[3] for row in rows(self.actions, self.ids["sentry"])], ["idle", "aim", "idle"])
        for role in ("quick", "slow"):
            for row in rows(self.actions, self.ids[role]):
                if row[3] == "aim" and row[7] <= 60:
                    self.assertIn(row[7], self.fired(role))
                    self.assertEqual(row[7] - row[6], 1)

    def test_missiles_leave_with_the_shot_and_arrive_on_their_own_tick(self):
        shots = [row for row in self.actions["shots"] if len(row) > 2]
        left = Counter((row[0], row[1]) for row in shots)
        self.assertEqual(left, {(e["tick"], e["actor"]): e["shots"] for e in self.thin["events"] if e["event"] == "fire"})
        ends = {-row[1]: row[0] for row in self.actions["shots"] if len(row) == 2}
        for n, row in enumerate(shots, 1):
            if n in ends:
                self.assertGreater(ends[n], row[0])
                self.assertEqual(ends[n], row[7])
        self.assertEqual(sorted(ends.values()), sorted(row[0] for row in self.actions["hits"] if row[4] == "arrive"))

    def test_the_axe_speeds_up_with_the_technology_and_matches_the_wood(self):
        done, = [e["tick"] for e in self.thin["events"] if e["event"] == "researched" and e["item"] == "double_bit_axe"]
        uid, hz = self.ids["cutter"], 2
        chopping = [t for t in range(1, 61) if told(self.actions, t)[uid][3] == "chop"]
        before, after = [t for t in chopping if t <= done], [t for t in chopping if t > done]
        self.assertTrue(len(before) > 20 and len(after) > 3)
        wood = [cargo + work / (hz * 1000000) for cargo, work in (row["cutter"] for row in self.thin["stock"])]
        done_by = {t: (row[6] + row[7] * (t - row[0])) * .4 for t in chopping for row in [told(self.actions, t)[uid]]}
        # The first strokes prepare the tree and give no wood yet.
        yielding = [t for t in chopping if wood[t - 1]]
        prepared = done_by[yielding[0]] - wood[yielding[0] - 1]
        self.assertGreater(len(yielding), len(chopping) - 8)
        for t in yielding:
            self.assertAlmostEqual(done_by[t] - prepared, wood[t - 1], delta=.02)
        pace = {t: told(self.actions, t)[uid][7] for t in chopping}
        self.assertAlmostEqual(pace[after[0]] / pace[before[-1]], 1.2, places=3)

    def test_the_log_is_bounded_and_says_where_it_ends(self):
        short = recording("pace", 60, rules=quick_rules(), rows=1500)["replay"]["actions"]
        self.assertEqual((self.actions["from"], self.actions["to"], self.actions["complete"]), (0, 60, True))
        self.assertFalse(short["complete"])
        self.assertTrue(0 < short["to"] < 60)
        self.assertLessEqual(len(json.dumps([short[k] for k in ("acts", "shots", "hits")], separators=(",", ":"))), 1500 + 20)
        self.assertEqual(short["acts"], [row for row in self.actions["acts"] if row[0] <= short["to"]])

    def test_watching_changes_neither_states_nor_events(self):
        form, _ = pace(quick_rules()).open()
        plain = Battle(form)
        with patch("sim.studio.battle.witness", side_effect=lambda w, tracks: standin.pinned()):
            plain.advance(60)
        watched = self.thin["battle"].world
        self.assertEqual((plain.error, plain.world.checksum()), ("", watched.checksum()))
        self.assertEqual(plain.world.events, watched.events)

    def test_without_a_tape_no_log_is_made(self):
        with patch.object(Film, "__init__", side_effect=AssertionError):
            battle = Battle(pace().open()[0])
            battle.advance(5)
            self.assertEqual(battle.error, "")


class Moments(Pinned):
    def test_trade_passengers_and_relics_are_single_moments(self):
        run = recording("service", 100, budget=THIN)
        actions, ids, events = run["replay"]["actions"], run["ids"], run["events"]
        self.assertLessEqual(len(run["replay"]["frames"]), 7)

        def seen(role, act):
            return [row[0] for row in rows(actions, ids[role]) if row[3] == act]

        def real(kind, role):
            return [e["tick"] for e in events if e["event"] == kind and e["actor"] == ids[role]]
        for role in ("cog", "cart"):
            self.assertEqual(seen(role, "load"), real("trade_loaded", role))
            self.assertEqual(seen(role, "unload"), real("trade_delivered", role))
            for tick in seen(role, "unload"):
                self.assertEqual((told(actions, tick + 1)[ids[role]][3], told(actions, tick + 1)[ids[role]][8]), ("walk", None))
        self.assertEqual(seen("ferry", "board"), [e["tick"] for e in events if e["event"] == "boarded"])
        self.assertEqual(seen("ferry", "land"), [e["tick"] + 1 for e in events if e["event"] == "unloaded"][:1])
        self.assertEqual(seen("rider", "inside"), real("boarded", "rider"))
        self.assertEqual((seen("pilgrim", "take"), seen("pilgrim", "store")), (real("relic_taken", "pilgrim"), real("relic_stored", "pilgrim")))
        healed = sum(e["amount"] for e in events if e["event"] == "heal")
        row = told(actions, max(real("heal", "healer")))[ids["healer"]]
        strokes = row[6] + row[7] * (max(real("heal", "healer")) - row[0])
        self.assertAlmostEqual(strokes * 3.3, healed, delta=.1)

    def test_rows_agree_with_every_picture(self):
        for name, ticks in (("economy", 200), ("service", 70), ("fight", 50)):
            with self.subTest(scene=name):
                form, _ = SCENES[name]().open()
                battle = Battle(form)
                log, frames = Film(battle), []

                def sampled(b):
                    log.note(b)
                    frames.append(b.snapshot())
                battle.advance(ticks, sampled=sampled)
                actions = log.news(whole=True)
                for frame in frames:
                    now = told(actions, frame["tick"])
                    for u in frame["units"]:
                        row = now[int(u["id"][1:])]
                        self.assertEqual((row[3], row[4], row[5], row[8], row[11]),
                                         (u["act"], u.get("face"), u.get("on"), u["cargo"] or None, u.get("why")))
                        self.assertEqual(row[0] == frame["tick"], True) if u["act"] in MOMENTS else None
                        self.assertEqual(row[6] is not None, u["act"] in BEATS or u["act"] in ("aim", "strike"))


class Between(Pinned):
    """Loads, orders and targets change between two pictures as well."""
    @staticmethod
    def latest(actions, name, uid, tick):
        return next((row for row in reversed(actions[name]) if row[1] == uid and row[0] <= tick), None)

    def load(self, actions, uid, tick):
        row, more = told(actions, tick)[uid], self.latest(actions, "loads", uid, tick)
        return more[3] if more and more[0] >= row[0] else row[9] or 0

    def test_every_tick_names_the_load_and_the_order_that_the_unit_had(self):
        for name, ticks, rules in (("recall", 60, None), ("pace", 60, quick_rules()), ("economy", 200, None), ("service", 100, None)):
            with self.subTest(scene=name):
                usual, thin = (recording(name, ticks, rules=rules, budget=b) for b in (None, THIN))
                actions, changed = thin["replay"]["actions"], 0
                self.assertEqual(usual["replay"]["actions"], actions)
                self.assertLess(len(thin["replay"]["frames"]), ticks / 4)
                for tick, row in enumerate(thin["truth"], 1):
                    for role, u in row.items():
                        uid = thin["ids"][role]
                        self.assertEqual(self.load(actions, uid, tick), u["carrying"], (role, tick))
                        self.assertEqual(self.latest(actions, "orders", uid, tick)[3], u["order"], (role, tick))
                        changed += u["carrying"] != (told(actions, tick)[uid][9] or 0)
                self.assertEqual(changed > 0, name != "service")    # the deeds alone would have been wrong

    def test_a_called_off_attack_leaves_no_target(self):
        run = recording("recall", 60)
        actions, ids = run["replay"]["actions"], run["ids"]
        quitter = ids["quitter"]
        self.assertEqual([e for e in run["events"] if e["event"] == "fire" and e["actor"] == quitter], [])
        picture = next(f for f in run["replay"]["frames"] if f["tick"] == 8)
        u = next(u for u in picture["units"] if u["id"] == f"u{quitter}")
        self.assertEqual((u["act"], u["order"], u["targetKind"], u["aimPoint"]), ("aim", "attack", "house", [11, 4]))
        self.assertEqual(self.latest(actions, "aims", quitter, 8)[3:9], ["attack", "house", 2, 11.0, 4.0])
        self.assertEqual((self.latest(actions, "orders", quitter, 9), self.latest(actions, "aims", quitter, 9)),
                         ([9, quitter, 1, "idle"], [9, quitter, 1, "idle"]))
        aimed = [row[4] for row in actions["aims"] if row[1] == ids["turner"] and len(row) > 4 and row[4]]
        self.assertEqual(list(dict.fromkeys(aimed)), ["barracks", "house"])
        # A target that only walks adds no rows, however long it is followed.
        self.assertLess(sum(row[1] == ids["chaser"] for row in actions["aims"]), 12)

    def test_the_log_keeps_the_three_causes_of_a_held_up_gatherer(self):
        for scene, ticks, role, why in (("recall", 60, "stray", "site"), ("economy", 80, "prisoner", "depot"), ("economy", 80, "cutter", "no_depot")):
            run = recording(scene, ticks)
            actions, uid = run["replay"]["actions"], run["ids"][role]
            self.assertEqual({row[11] for row in rows(actions, uid) if row[3] == "wait" and row[11:]}, {why})
            self.assertEqual((told(actions, ticks)[uid][3], told(actions, ticks)[uid][11]), ("wait", why))

    def test_a_seat_hears_nothing_about_targets(self):
        battle = Battle(SCENES["recall"]().open()[0])
        with patch.object(film, "RECENT", 30):
            log = Film(battle)
            battle.advance(60, sampled=log.note)
        whole = log.news(whole=True)
        self.assertGreater(whole["from"], 0)
        # A noisy referee can lose rows before a seat does. Compare each view
        # with the unabridged recording at its own boundary.
        every = recording("recall", 60)["replay"]["actions"]
        starts = []
        for seat in (1, 2):
            own = log.news(seat, whole=True)
            start = own["from"]
            starts.append(start)
            self.assertFalse({"aims", "shots", "hits", "shot"} & own.keys())
            for name in ("acts", "base", "loads", "orders"):
                self.assertTrue(all(row[2] == seat for row in own[name]))
            for name in ("acts", "loads", "orders"):
                self.assertEqual([r for r in own[name] if not start or r[0] > start],
                                 [r for r in every[name] if r[2] == seat and (not start or r[0] > start)])
            for tick in range(start, 61):
                expected = {k: r for k, r in told(every, tick).items() if r[2] == seat}
                current = told(own, tick)
                self.assertEqual({k: (r[3:6], r[8:]) for k, r in current.items()},
                                 {k: (r[3:6], r[8:]) for k, r in expected.items()})
                for uid in expected:
                    self.assertEqual(self.load(own, uid, tick), self.load(every, uid, tick))
                    self.assertEqual(self.latest(own, "orders", uid, tick)[3],
                                     self.latest(every, "orders", uid, tick)[3])
        self.assertGreater(max(starts), 0)
        self.assertLess(min(starts), whole["from"])

    def test_a_short_memory_knows_loads_orders_and_targets_from_the_start(self):
        logs = []
        for keep in (40, 10**6):
            battle = Battle(SCENES["economy"]().open()[0])
            with patch.object(film, "RECENT", keep):
                logs.append(Film(battle))
                battle.advance(160, sampled=logs[-1].note)
        short, every = (log.news(whole=True) for log in logs)
        self.assertGreater(short["from"], 100)
        for tick in range(short["from"], 161):
            for uid, row in told(short, tick).items():
                self.assertEqual(self.load(short, uid, tick), self.load(every, uid, tick), (uid, tick))
                self.assertEqual(self.latest(short, "orders", uid, tick)[3], self.latest(every, "orders", uid, tick)[3])
                self.assertEqual(self.latest(short, "aims", uid, tick), self.latest(every, "aims", uid, tick))


class Live(Pinned):
    def test_sparse_batches_keep_the_exact_budget_and_release_their_input_lists(self):
        window = film._Recent(0, film.OWN)
        initial = [0, 1, 1, "idle"]
        first = dict(acts=[initial], loads=[], orders=[[0, 1, 1, "idle"]])
        window.add(0, first)
        # The queue owns only references to the rows. The caller can recycle
        # the large number of tiny per-seat batch containers immediately.
        first["acts"].clear()
        first["orders"].clear()
        for tick in range(1, 7999):
            window.add(tick, dict(acts=[[tick, 1, 1, "idle", tick % 8]], loads=[], orders=[]))
        self.assertEqual((window.held, window.lost), (8000, 0))
        start = window.news(7998, False)
        self.assertNotIn("from", start)
        self.assertIs(start["acts"][0], initial)
        self.assertEqual([r[0] for r in start["acts"]], list(range(7999)))
        self.assertEqual(start["orders"], [[0, 1, 1, "idle"]])
        window.add(7999, dict(acts=[[7999, 1, 1, "idle", 7]], loads=[], orders=[]))
        self.assertEqual((window.held, window.lost), (7999, 1))  # two-row batch evicted together
        self.assertEqual(window.news(7999, False),
                         dict(to=7999, acts=[[7999, 1, 1, "idle", 7]], loads=[], orders=[]))
        self.assertEqual(window.news(7999, False), dict(to=7999, acts=[], loads=[], orders=[]))

    def test_a_missed_load_alone_resets_all_streams_and_same_tick_edits_are_ordered(self):
        window = film._Recent(0, film.OWN)
        with patch.object(film, "RECENT", 3):
            window.add(0, dict(acts=[[0, 1, 1, "idle"]], loads=[], orders=[[0, 1, 1, "idle"]]))
            window.news(0, True)
            window.add(1, dict(acts=[], loads=[[1, 1, 1, 2]], orders=[]))
            for amount in (3, 4, 5):
                window.add(2, dict(acts=[], loads=[[2, 1, 1, amount]], orders=[]))
            result = window.news(2, False)
            self.assertEqual(result["from"], 1)
            self.assertEqual(result["base"], [[1, 1, 1, "idle"]])
            self.assertEqual(result["orders"], [[1, 1, 1, "idle"]])
            self.assertEqual(result["loads"], [[1, 1, 1, 2], *[[2, 1, 1, i] for i in (3, 4, 5)]])
            window.add(2, dict(acts=[], loads=[], orders=[[2, 1, 1, "move"]]))
            self.assertEqual(window.news(2, False),
                             dict(to=2, acts=[], loads=[], orders=[[2, 1, 1, "move"]]))

    def test_messages_join_up_and_a_seat_hears_of_its_own_units_only(self):
        room = Room(standin.profiles(), None)
        form, ids = SCENES["fight"]().open()
        battle = Battle(form)
        room.adopt(battle, Tape(battle), type("P", (), dict(ticks=[], reason="", capture=lambda *a: None))())
        first = room.message()["actions"]
        rowsets, to = list(first["acts"]), first["to"]
        for n in (1, 7, 2, 8, 8, 1):
            battle.advance(n, sampled=room.sample)
            news = room.message()["actions"]
            self.assertNotIn("from", news)
            self.assertTrue(all(to < row[0] <= news["to"] for row in news["acts"]))
            rowsets, to = rowsets + news["acts"], news["to"]
        whole = room.tape.film.news(whole=True)
        self.assertEqual((whole["from"], whole["acts"]), (0, rowsets))
        own = room.tape.film.news(1, whole=True)
        self.assertEqual({row[2] for row in own["acts"]}, {1})
        self.assertFalse({"shots", "hits"} & own.keys())
        self.assertEqual(room.message()["actions"]["acts"], [])

    def test_a_short_memory_still_starts_from_a_complete_state(self):
        form, _ = SCENES["economy"]().open()
        battle = Battle(form)
        with patch.object(film, "RECENT", 40):
            log = Film(battle)
            battle.advance(120, sampled=log.note)
        whole = Film.news(log, whole=True)
        self.assertGreater(whole["from"], 0)
        full = Battle(SCENES["economy"]().open()[0])
        every = Film(full)
        full.advance(120, sampled=every.note)
        for tick in range(whole["from"], 121):
            short, long = told(whole, tick), told(every.news(whole=True), tick)
            self.assertEqual({k: (r[3:6], r[8:]) for k, r in short.items()},
                             {k: (r[3:6], r[8:]) for k, r in long.items() if r[3] not in film.CUT})
            for uid, row in short.items():
                if row[3] in BEATS:
                    other = long[uid]
                    self.assertAlmostEqual(row[6] + row[7] * (tick - row[0]), other[6] + other[7] * (tick - other[0]), delta=.01)

    def test_a_restored_battle_goes_on_with_the_same_rows(self):
        self.enterContext(patch.dict(_CLASSES, {"tests.Script": Script}))

        def start():
            return Battle(SCENES["pace"]().open()[0])
        battle = start()
        battle.advance(13)
        copy = restore(freeze(battle), start())
        logs = [Film(battle), Film(copy)]
        for b, log in zip((battle, copy), logs):
            b.advance(20, sampled=log.note)
        self.assertEqual(logs[0].news(whole=True), logs[1].news(whole=True))

    def test_the_dead_leave_one_row(self):
        stage = SCENES["fight"]()
        stage.put("victim", 2, "archer", 30.5, 28.5, hp=1)
        stage.put("killer", 1, "archer", 27.5, 28.5)
        stage.order(1, "victim", "move", step=(0, 1))
        stage.order(3, "killer", "attack", "victim")
        form, ids = stage.open()
        battle = Battle(form)
        log = Film(battle)
        battle.advance(30, sampled=log.note)
        died, = [e["tick"] for e in battle.world.events if e["event"] == "death" and e["actor"] == ids["victim"]]
        last = rows(log.news(whole=True), ids["victim"])[-1]
        self.assertEqual((last[0], last[3], last[5]), (died, "fell", "archer"))
        self.assertEqual(sum(row[3] == "fell" for row in rows(log.news(whole=True), ids["victim"])), 1)
        self.assertNotIn("fell", [row[3] for row in log.news(1, whole=True)["acts"]])


class Catalogue(Pinned):
    def test_each_mode_states_its_own_deeds(self):
        self.enterContext(patch("sim.studio.server.load_index", lambda pair: standin.INDEX))
        listed = {mode: {row["kind"]: set(row["deeds"]) for row in metadata_for(mode, pair, {})["units"]}
                  for mode, pair in standin.profiles().items()}
        match, arena = listed["match"], listed["arena"]
        self.assertIn("heal", match["monk"])
        for kind in ("trade_cart", "trade_ship"):
            self.assertEqual((match[kind], arena[kind]), ({"load", "unload"}, set()))
        self.assertNotIn("heal", arena["monk"])
        self.assertLessEqual({"forage", "hunt", "fish", "repair"}, match["villager"])
        self.assertFalse({"forage", "hunt", "repair"} & arena["villager"])
        self.assertEqual((match["transport"], match["fishing_ship"]), ({"board", "land"}, {"fish", "unload"}))


@unittest.skipUnless(LIBRARY, "set SIM_NATIVE_LIBRARY to a library built from sim/native")
class Native(Pinned):
    """The optional Rust modules leave the same log. They are never on unless this file asks."""
    def played(self, name):
        if name != "mixed":
            out = recording(name, 60)
            return out["battle"].world, out["replay"]["actions"]
        # Area missiles, a script against the built-in policy, and an army on both sides.
        battle = mixed().battle
        log = Film(battle)
        battle.advance(72, sampled=log.note)
        self.assertEqual(battle.error, "")
        return battle.world, log.news(None, whole=True)

    def test_every_module_leaves_the_log_that_python_leaves(self):
        self.assertEqual(unified.provenance(LIBRARY)["library"]["problems"], [])
        used = set()
        for name in ("fight", "economy", "service", "pace", "recall", "mixed"):
            with self.subTest(scene=name):
                world, actions = self.played(name)
                with unified.use_modules(LIBRARY) as kit:
                    other, native = self.played(name)
                self.assertEqual(native, actions)
                self.assertEqual((other.checksum(), other.events), (world.checksum(), world.events))
                used |= {module for module, row in kit.report().items() if row["backend"] == "rust"}
                if name == "mixed":
                    flown = [e for e in world.events if e["event"] == "impact"]
                    self.assertTrue(flown)
                    self.assertEqual(sum(row[0] is not None and row[8] is not None for row in actions["hits"]), len(flown))
        self.assertEqual(used, set(unified.MODULES))


if __name__ == "__main__":
    unittest.main()
