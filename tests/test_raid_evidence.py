"""Sample provenance and starting-tech evidence checks for sim/raid_report.py."""
from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from sim import Order, Rules, Slot, World
from sim import raid_report
from sim.map import Grid
from sim.match import Match, setup as match_setup
from sim.raid_report import RaidSampler, _initial_techs, summarize
from sim.run import run

STANDARD = Rules.load(Path(raid_report.__file__).with_name("standard.json"))


def _trigger_rules() -> Rules:
    """Standard rules plus a civ whose on_research triggers make plain age techs effective."""
    data = STANDARD.export()
    data["label"] = "synthetic-raid-evidence"
    data["civilizations"]["artisan"] = {
        "on_research": {
            "feudal": [{"targets": ["villager"], "add": {"hp": 5}}],
            "castle_age": [{"targets": ["villager"], "multiply": {"work_multiplier": 1.1}}],
        }
    }
    return Rules.from_dict(data)


def _duel(*, seed=41, trace=True, villager_x=12.0, limit_s=60, rules=None, victory="last_standing"):
    w = World(Grid.plain(30, 20), [Slot(2, team=1), Slot(5, team=2)], seed=seed, limit_s=limit_s,
              trace=trace, rules=rules, victory=victory)
    knight = w.spawn(2, "knight", (8.0, 10.0))
    vill = w.spawn(5, "villager", (villager_x, 10.0))
    w.spawn(5, "town_center", (22, 10), garrison=4)
    w._refresh()
    return w, knight, vill


def _play(w, orders, ticks, sampler=None, sample_until=None):
    if sampler is not None:
        sampler(w)
    for _ in range(ticks):
        w.step(orders if w.tick == 0 else None)
        if sampler is not None and (sample_until is None or w.tick <= sample_until):
            sampler(w)


class TestInitialTechs(unittest.TestCase):
    def test_initial_techs_match_world_for_mixed_civs_ages_and_slot_techs(self):
        rules = _trigger_rules()
        slots = [
            Slot(3, team=1, age=3, civ="artisan", techs=("fletching",)),
            Slot(6, team=1, age=2),
            Slot(9, team=2, age=2, civ="agrarian", techs=("forging", "scale")),
            Slot(12, team=2, age=1, civ="artisan"),
        ]
        w = World(Grid.plain(24, 24), slots, seed=7, trace=True, rules=rules)
        for slot in slots:
            self.assertEqual(_initial_techs(w, slot), w.players[slot.id].techs, slot)
        # Plain age techs only count through the on_research trigger.
        self.assertEqual(w.players[3].techs, ["feudal", "castle_age", "fletching"])
        self.assertEqual(w.players[6].techs, [])
        self.assertEqual(w.players[12].techs, [])
        w.step()
        self.assertEqual(summarize(w)["errors"], [])

    def test_replayed_research_matches_and_silent_tech_is_reported(self):
        w = World(Grid.plain(24, 16), [Slot(1, team=1, age=2, civ="artisan", stock=(500, 500, 500, 500)),
                                       Slot(2, team=2)], seed=8, trace=True, rules=_trigger_rules())
        smith = w.spawn(1, "smith", (6.5, 8.5))
        w.spawn(2, "villager", (20.0, 8.0))
        w.advance({1: [Order(smith, "research", item="fletching")]}, until=w.ticks(40))
        self.assertEqual(w.players[1].techs, ["feudal", "fletching"])
        self.assertEqual(summarize(w)["errors"], [])

        w.players[2].techs.append("forging")  # no researched event
        codes = [e["code"] for e in summarize(w)["errors"]]
        self.assertIn("techs_mismatch", codes)


class TestSampleBinding(unittest.TestCase):
    def test_same_seed_and_seats_with_other_layout_orders_rules_or_end_are_rejected(self):
        base, knight, vill = _duel()
        attack = {2: [Order(knight, "attack", base.contact_id(2, vill))]}
        retreat = {2: [Order(knight, "move", point=(2.0, 10.0))]}

        a = base.fork()
        sampler = RaidSampler()
        _play(a, attack, 30, sampler)
        rep = summarize(a, samples=sampler)
        self.assertEqual(rep["sampling"]["binding"], {"status": "verified", "unverified": []})
        self.assertFalse(any(u["kind"] == "sample_binding" for u in rep["unknowns"]))
        exported = sampler.export()
        self.assertEqual(summarize(a, samples=exported), rep)

        orders = base.fork()
        _play(orders, retreat, 30)
        layout, k2, v2 = _duel(villager_x=13.0)
        _play(layout, {2: [Order(k2, "attack", layout.contact_id(2, v2))]}, 30)
        rules, k3, v3 = _duel(rules=STANDARD)
        _play(rules, {2: [Order(k3, "attack", rules.contact_id(2, v3))]}, 30)
        limit, k4, v4 = _duel(limit_s=61)
        _play(limit, {2: [Order(k4, "attack", limit.contact_id(2, v4))]}, 30)
        sandbox, k5, v5 = _duel(victory="sandbox")
        _play(sandbox, {2: [Order(k5, "attack", sandbox.contact_id(2, v5))]}, 30)
        for name, other in (("orders", orders), ("layout", layout), ("rules", rules),
                            ("limit", limit), ("victory", sandbox)):
            self.assertEqual((other.seed, sorted(other.players), other.tick), (a.seed, sorted(a.players), a.tick))
            for payload in (sampler, exported):
                with self.subTest(name=name, payload=type(payload).__name__):
                    with self.assertRaises(ValueError):
                        summarize(other, samples=payload)

    def test_end_state_rejects_other_world_without_event_log(self):
        base, knight, vill = _duel(trace=False)
        a = base.fork()
        sampler = RaidSampler()
        _play(a, {2: [Order(knight, "attack", base.contact_id(2, vill))]}, 30, sampler)
        b = base.fork()
        _play(b, {2: [Order(knight, "move", point=(2.0, 10.0))]}, 30)
        self.assertEqual(b.events, [])
        rep = summarize(a, partial=True, samples=sampler)
        self.assertEqual(rep["sampling"]["binding"], {"status": "unknown", "unverified": ["event_history"]})
        self.assertTrue(any(u["kind"] == "sample_binding" for u in rep["unknowns"]))
        with self.assertRaises(ValueError):
            summarize(b, partial=True, samples=sampler)

    def test_insufficient_evidence_is_unknown_not_verified(self):
        base, knight, vill = _duel()
        w = base.fork()
        sampler = RaidSampler()
        _play(w, {2: [Order(knight, "attack", base.contact_id(2, vill))]}, 30, sampler, sample_until=20)
        rep = summarize(w, samples=sampler)
        self.assertEqual(rep["sampling"]["binding"], {"status": "unknown", "unverified": ["end_state"]})
        self.assertEqual(rep["players"]["2"]["exposure_and_pursuit"]["status"], "sampled_periodic")

        stripped = dict(sampler.export(), binding=None)
        rep_stripped = summarize(w, samples=stripped)
        self.assertEqual(rep_stripped["sampling"]["binding"]["status"], "unbound")
        entry = next(u for u in rep_stripped["unknowns"] if u["kind"] == "sample_binding")
        self.assertEqual(entry["unverified"], ["config", "event_history", "end_state"])

        # A log that is cut while sampling stops event verification instead of passing silently.
        cut, knight2, vill2 = _duel()
        s2 = RaidSampler()
        s2(cut)
        cut.step({2: [Order(knight2, "attack", cut.contact_id(2, vill2))]})
        s2(cut)
        cut.events.clear()
        cut.step()
        s2(cut)
        rep_cut = summarize(cut, partial=True, samples=s2)
        self.assertEqual(rep_cut["sampling"]["binding"], {"status": "unknown", "unverified": ["event_history"]})

    def test_sampler_refuses_a_second_world_and_tampered_rows(self):
        base, knight, vill = _duel()
        a, b = base.fork(), base.fork()
        sampler = RaidSampler()
        sampler(a)
        b.step()
        with self.assertRaises(ValueError):
            sampler(b)
        sampler.reset()
        sampler(b)  # reset rebinds explicitly

        w = base.fork()
        s = RaidSampler()
        _play(w, {2: [Order(knight, "attack", base.contact_id(2, vill))]}, 12, s)
        doc = s.export()
        doc["samples"][-1]["exposures"] = []
        doc["samples"][-1]["rams"] = []
        doc["samples"][0]["exposures"] = [{"id": knight, "owner": 2, "kind": "knight", "order_verb": "idle",
                                          "building_kinds": ["town_center"], "building_owners": [5],
                                          "pursuing_worker": True}]
        with self.assertRaises(ValueError):
            summarize(w, samples=doc)
        # Unbound rows must still name units that exist in the event history.
        fake = [{"tick": 0, "rams": [{"id": 999, "owner": 2, "kind": "ram", "order_verb": "idle"}]}]
        with self.assertRaises(ValueError):
            summarize(w, samples=fake)
        wrong_owner = [{"tick": 0, "rams": [{"id": knight, "owner": 5, "kind": "knight", "order_verb": "idle"}]}]
        with self.assertRaises(ValueError):
            summarize(w, samples=wrong_owner)

    def test_no_per_tick_state_snapshot(self):
        base, knight, vill = _duel()
        w = base.fork()
        sampler = RaidSampler()
        real = raid_report._end_digest
        with mock.patch.object(raid_report, "_end_digest", side_effect=real) as spy, \
                mock.patch.object(raid_report, "_config_digest", side_effect=raid_report._config_digest) as cfg:
            _play(w, {2: [Order(knight, "attack", base.contact_id(2, vill))]}, 40, sampler)
            self.assertEqual(spy.call_count, 0)
            self.assertEqual(cfg.call_count, 1)
            sampler.export()
            self.assertEqual(spy.call_count, 1)

    def test_seeds_extra_order_and_mirrored_seats(self):
        cfg = Match(teams=(1, 1, 2), strategies=("rush", "balanced", "rush"), limit_s=40, hz=2, interval=2.0)
        for seed in (311, 312, 313):
            w, bots = match_setup(cfg, seed=seed, trace=True)
            s = RaidSampler()
            run(w, bots, interval=cfg.interval, sample=s)
            rep = summarize(w, samples=s)
            self.assertEqual(rep["sampling"]["binding"]["status"], "verified", seed)
            self.assertEqual(rep["errors"], [], seed)

            # Same seed, seats and opening, one extra player order at tick 0.
            o, obots = match_setup(cfg, seed=seed, trace=True)
            seat = min(o.players)
            uid = min(u.id for u in o.units.values() if u.owner == seat and u.kind == "villager")
            o.step({seat: [Order(uid, "move", point=(o.units[uid].x, o.units[uid].y + 1.0))]})
            run(o, obots, interval=cfg.interval)
            # Mirrored seats keep seed and seat IDs but change slot facing and placement.
            m, mbots = match_setup(cfg, seed=seed, trace=True, reverse=True)
            run(m, mbots, interval=cfg.interval)
            for other in (o, m):
                self.assertEqual((other.seed, sorted(other.players), other.tick), (w.seed, sorted(w.players), w.tick))
                self.assertNotEqual(other.events, w.events)
                with self.assertRaises(ValueError):
                    summarize(other, samples=s.export())


if __name__ == "__main__":
    unittest.main()
