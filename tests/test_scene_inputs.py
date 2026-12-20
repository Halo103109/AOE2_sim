"""Check scene inputs against real seat identities and generated maps."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from sim import Rules, reset
from sim.economy import audit
from sim.match import Match, openings, setup
from sim.per import for_match, parse
from sim.session import Limits, Session


STANDARD = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")


def scene():
    return dict(
        schema="sim.scenario.v1", map=dict(width=60, height=24),
        slots=[dict(id=k, team=1 if k != 21 else None, stock=[500]*4, age=3)
               for k in (2, 9, 21)],
        units=[dict(label=name, owner=k, kind=kind, pos=pos)
               for name, k, kind, pos in (
                   ("home", 2, "market", (6, 6)), ("ally", 9, "market", (44, 6)),
                   ("cart", 2, "trade_cart", (9, 6)), ("ally_worker", 9, "villager", (15, 9)),
                   ("enemy", 21, "scout", (18, 9)), ("guard", 2, "knight", (14, 9)),
                   ("monk", 2, "monk", (12, 9)))],
        systems=dict(relations=dict(shared_vision=True, locked_teams=False),
                     exchange={}, battlefield=dict(healers=dict(monk=dict(range=4, rate=4)))),
        orders=[],
    )


class SceneInputs(TestCase):
    def test_label_to_handle_and_numeric_peer(self):
        cfg = scene()
        cfg["orders"] = [
            dict(owner=2, actor="home", verb="tribute", target=9, item="wood"),
            dict(owner=2, actor="cart", verb="trade", target="ally"),
            dict(owner=2, actor="guard", verb="attack", target="enemy"),
            dict(owner=9, actor="ally_worker", verb="offer_truce", target=21),
        ]
        w = reset(cfg, rules=STANDARD)
        self.assertEqual(4, w.counts["accepted"])
        self.assertGreater(w.players[9].stock[1], 500)
        w.advance({}, until=100)
        audit(w)
        self.assertGreater(w.counts["trade_delivered"], 0)
        session = Session.scenario(cfg, rules=STANDARD)
        session.step({k: [] for k in session.required})
        self.assertEqual(Session.loads(session.dumps()).checksum, session.checksum)

    def test_ally_healing_is_also_addressed_by_label(self):
        cfg = scene()
        cfg["units"][3]["hp"] = 9
        cfg["orders"] = [dict(owner=2, actor="monk", verb="heal", target="ally_worker")]
        w = reset(cfg, rules=STANDARD)
        w.advance({}, until=4)
        self.assertGreater(next(u.hp for u in w.units.values()
                                if u.kind == "villager" and u.owner == 9), 9)

    def test_hidden_station_and_raw_target_ids_do_not_resolve(self):
        cfg = scene()
        cfg["systems"]["relations"]["shared_vision"] = False
        cfg["orders"] = [dict(owner=2, actor="cart", verb="trade", target="ally")]
        with self.assertRaisesRegex(ValueError, "outside"):
            reset(cfg, rules=STANDARD)
        cfg["orders"][0]["target"] = (9 << 32) + 1
        with self.assertRaisesRegex(ValueError, "label"):
            reset(cfg, rules=STANDARD)
        cfg["orders"] = [dict(owner=2, actor="home", verb="tribute", target=True, item="wood")]
        with self.assertRaises(ValueError):
            reset(cfg, rules=STANDARD)

    def test_numeric_relic_target(self):
        cfg = scene()
        cfg["systems"]["objectives"] = dict(
            relics=[dict(id=73, pos=[15, 9])],
            relic_rules=dict(carriers=["villager"], depositories=["market"]))
        cfg["orders"] = [dict(owner=9, actor="ally_worker", verb="take_relic", target=73)]
        w = reset(cfg, rules=STANDARD)
        w.step()
        self.assertEqual(1, w.counts["accepted"])
        self.assertTrue(any(e["event"].startswith("relic") for e in w.events))

    def test_script_seats_get_generated_terrain_and_public_starts_only(self):
        book = openings(Path(__file__).resolve().parents[1] / "combined.json")
        program = parse("(defrule (can-train villager) => (train villager))")
        for terrain in ("open", "coast", "islands"):
            cfg = Match(teams=(7, 7, 9), terrain=terrain, rotation=1)
            for reverse in (False, True):
                with self.subTest(terrain=terrain, reverse=reverse):
                    args = dict(seed=42, reverse=reverse, rules=STANDARD, book=book)
                    w, bots = setup(cfg, **args)
                    bot = for_match(program, cfg, 3, humans=(1, 2), **args)
                    self.assertEqual(bot.seat.grid.rows, w.grid.rows)
                    self.assertEqual(bot.seat.starts[3], bots[3].home)
                    self.assertEqual(bot.support.shore, bots[3].shore)
                    self.assertTrue(w.grid.forest)
                    self.assertFalse(bot.seat.grid.forest)
                    self.assertFalse(bot.seat.grid.solid)
                    self.assertTrue(w.observe(3).resources)
                    self.assertIn("train", {o.verb for o in bot(w.observe(3))})
        self.assertNotIn("terrain_kind", book)

    def test_match_budgets_before_map_generation(self):
        for config in ({"forests": {"groves": 50, "max_size": 50}},
                       {"minerals": {"gold_per_seat": 20, "cluster_size": 500}},
                       {"river": {"meander": 4096}}, {"hills": {"count": 100000}}):
            with self.subTest(config=config), patch("sim.landscape.layout") as make:
                with self.assertRaisesRegex(ValueError, "budget"):
                    Session.match(book=dict(openings(), landscape=config),
                                  limits=Limits(entities=200, cells=10000))
                make.assert_not_called()
        for invalid in (0, [], False, ""):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                Session.match(book=dict(openings(), landscape=invalid))
        for disabled in (None, {}, {"enabled": False, "hills": {"count": 100000}}):
            s = Session.match(book=dict(openings(), landscape=disabled),
                              limits=Limits(entities=200, cells=10000))
            self.assertEqual(s.tick, 0)
