"""End-to-end multiseat dynamic diplomacy, garrison/transport, and differential isolation checks."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sim import Order, Rules
from sim.perspectives import expand, export_seat, export_seats
from sim.reproduce import compare, trim
from sim.session import Session

RULES = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")
ROWS = ["." * 64 for _ in range(18)] + ["~" * 64 for _ in range(10)]


def _coastal_scenario(*, hidden_variant=False):
    """Four non-contiguous seats (2, 7, 15, 29) on a land+coast map with dynamic relations."""
    cfg = {
        "schema": "sim.scenario.v1",
        "map": list(ROWS),
        "seed": 409,
        "hz": 4,
        "limit_s": 120,
        "victory": "sandbox",
        "systems": {"relations": {"locked_teams": False, "shared_vision": True, "truce_s": 2}},
        "slots": [
            {"id": 2, "stock": [400, 400, 400, 400], "age": 3},
            {"id": 7, "stock": [400, 400, 400, 400], "age": 3},
            {"id": 15, "stock": [400, 400, 400, 400], "age": 3},
            {"id": 29, "stock": [400, 400, 400, 400], "age": 3},
        ],
        "units": [
            {"label": "tc2", "owner": 2, "kind": "town_center", "pos": [6.0, 8.0]},
            {"label": "v2", "owner": 2, "kind": "villager", "pos": [8.5, 8.5]},
            {"label": "s2", "owner": 2, "kind": "scout", "pos": [10.5, 16.5]},
            {"label": "s7", "owner": 7, "kind": "scout", "pos": [26.5, 16.5]},
            {"label": "f7", "owner": 7, "kind": "farm", "pos": [22.0, 12.0]},
            {"label": "s15", "owner": 15, "kind": "scout", "pos": [48.5, 10.5]},
            {"label": "tc29", "owner": 29, "kind": "town_center", "pos": [30.0, 12.0]},
            {"label": "v29", "owner": 29, "kind": "villager", "pos": [28.0, 14.5]},
            {"label": "dock29", "owner": 29, "kind": "dock", "pos": [29.5, 19.5]},
            {"label": "f29", "owner": 29, "kind": "fishing_ship", "pos": [27.5, 19.5]},
            {"label": "tr29", "owner": 29, "kind": "transport", "pos": [25.5, 18.5]},
            {"label": "k29_shore", "owner": 29, "kind": "knight", "pos": [25.5, 17.5]},
            {"label": "k29_far", "owner": 29, "kind": "knight", "pos": [52.5, 10.5]},
            {"label": "tc29_far", "owner": 29, "kind": "town_center", "pos": [56.0, 6.0]},
            {"label": "v29_far", "owner": 29, "kind": "villager", "pos": [54.0, 8.5]},
        ],
        "nodes": [
            {"label": "wood2", "kind": "wood", "pos": [9.0, 8.0], "amount": 200},
            {"label": "gold7", "kind": "gold", "pos": [24.0, 15.0], "amount": 300},
            {"label": "gold15", "kind": "gold", "pos": [50.0, 12.0], "amount": 400},
        ],
    }
    if hidden_variant:
        cfg["units"].insert(0, {"label": "hid_m29", "owner": 29, "kind": "militia", "pos": [58.5, 14.5]})
        cfg["nodes"].insert(0, {"label": "hid_st", "kind": "stone", "pos": [59.0, 16.0], "amount": 500})
        for u in cfg["units"]:
            if u["label"] == "k29_far":
                u["pos"] = [51.5, 12.5]
        for n in cfg["nodes"]:
            if n["label"] == "gold15":
                n["amount"] = 180
        cfg["slots"][3]["stock"] = [1200, 1200, 1200, 1200]
    return cfg


def _own(session, seat, kind, *, min_x=0.0):
    return next(u.id for u in session.observe(seat).own if u.kind == kind and u.pos[0] >= min_x)


def _ally(session, a, b, *, name="alliance"):
    ua, ub = _own(session, a, "scout"), _own(session, b, "scout")
    session.step({k: ([Order(ua, f"offer_{name}", b)] if k == a else []) for k in session.seats}, ticks=1)
    session.step({k: ([Order(ub, f"accept_{name}", a)] if k == b else []) for k in session.seats}, ticks=1)


def _export_both(session, seat):
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "s.json"
        sig = session.save(path)
        full = export_seat(path, seat, mode="full", expected=sig)
        delta = export_seat(path, seat, mode="delta", expected=sig)
    return full, delta


class MultiseatVisibilityTests(unittest.TestCase):
    def test_dynamic_diplomacy_non_transitive_vision_truce_and_perspectives(self):
        s = Session.scenario(_coastal_scenario(), rules=RULES.export())
        s2, s7, s15 = _own(s, 2, "scout"), _own(s, 7, "scout"), _own(s, 15, "scout")

        # Chain 2 <-> 7 <-> 15: direct partners share vision, third-party vision never propagates.
        _ally(s, 2, 7)
        _ally(s, 7, 15)
        v2, v7 = s.observe(2), s.observe(7)
        self.assertEqual((v2.allies, v2.partners, v2.vision), ((2, 7), (2, 7), (2, 7)))
        self.assertEqual((v7.partners, v7.vision), ((2, 7, 15), (2, 7, 15)))
        # Seat 2 sees gold7 (own handle -2) and 29's coastal units, never 15/k29_far/gold15 or 7's farm.
        self.assertEqual([(r[0], r[1], r[2]) for r in v2.resources],
                         [(-1, "wood", (9.0, 8.0)), (-2, "gold", (24.0, 15.0))])
        self.assertEqual({c.owner for c in v2.visible}, {7, 29})
        self.assertTrue(all(c.pos[0] < 40.0 for c in v2.visible))
        self.assertEqual(v2.relations.incoming, ())
        self.assertEqual(v2.relations.outgoing, ())
        # Seat 7 sees both 15 and 29's east units + gold15 via 15.
        self.assertIn((50.0, 12.0), {r[2] for r in v7.resources})
        self.assertIn(15, {c.owner for c in v7.visible})

        # Move s2 close enough to see s7 directly (not dock29), then break 2-7 alliance.
        s.step({2: [Order(s2, "move", point=(19.0, 16.5))], 7: [], 15: [], 29: []}, ticks=32)
        s.step({2: [Order(s2, "break_alliance", 7)], 7: [], 15: [], 29: []}, ticks=1)
        v2_broke = s.observe(2)
        self.assertEqual((v2_broke.allies, v2_broke.partners, v2_broke.vision), ((2,), (2,), (2,)))
        s7_handle = next(c.id for c in v2_broke.visible if c.owner == 7 and c.kind == "scout")
        self.assertTrue(any(c.owner == 29 and c.kind == "dock" for c in v2_broke.memory))

        # Truce 2 <-> 15 protects from combat (15 in allies) without sharing vision or partners.
        _ally(s, 2, 15, name="truce")
        v2_truce = s.observe(2)
        self.assertEqual((v2_truce.allies, v2_truce.partners, v2_truce.vision), ((2, 15), (2,), (2,)))
        self.assertNotIn((50.0, 12.0), {r[2] for r in v2_truce.resources})
        self.assertNotIn(15, {c.owner for c in v2_truce.visible})
        # Truce expires after truce_s=2s (8 ticks).
        s.step({k: [] for k in s.seats}, ticks=9)
        self.assertEqual(s.observe(2).allies, (2,))

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "dyn.json"
            sig = s.save(path)
            full_docs = export_seats(path, [2, 7, 15, 29], mode="full", expected=sig)
            delta_docs = export_seats(path, [2, 7, 15, 29], mode="delta", expected=sig)
        for seat in (2, 7, 15, 29):
            self.assertEqual(expand(delta_docs[seat]), full_docs[seat])
        f2 = full_docs[2]
        self.assertEqual([f["view"]["allies"] for f in f2["frames"]],
                         [[2], [2], [2, 7], [2, 7], [2, 7], [2, 7], [2], [2], [2, 15], [2]])
        # Regression: s7 was first discovered as ally, then became a visible enemy on break_alliance.
        self.assertIn(s7_handle, f2["frames"][6]["changes"]["enemies_visible"])
        all_enemy_ids = {cid for fr in f2["frames"] for cid in fr["changes"].get("enemies_visible", ())}
        self.assertEqual(f2["summary"]["discovered_enemies"], len(all_enemy_ids))
        self.assertNotIn("52.5", str(f2))
        self.assertNotIn("50.0", str(f2))

    def test_enemy_garrison_dock_and_transport_hide_rediscover_and_stale_resource(self):
        s = Session.scenario(_coastal_scenario(), rules=RULES.export())
        _ally(s, 2, 7)
        vis = {c.kind: c for c in s.observe(2).visible if c.owner == 29}
        h_v, h_f, h_k = vis["villager"].id, vis["fishing_ship"].id, vis["knight"].id
        tc29, v29 = _own(s, 29, "town_center", min_x=20), _own(s, 29, "villager", min_x=20)
        dock29, f29 = _own(s, 29, "dock"), _own(s, 29, "fishing_ship")
        tr29, k29 = _own(s, 29, "transport"), _own(s, 29, "knight", min_x=20)

        # Visible enemies board land TC garrison, water dock garrison, and shore transport.
        s.step({2: [], 7: [], 15: [], 29: [
            Order(v29, "board", tc29), Order(f29, "board", dock29), Order(k29, "board", tr29),
        ]}, ticks=8)
        v2 = s.observe(2)
        self.assertEqual({c.kind for c in v2.visible if c.owner == 29}, {"town_center", "dock", "transport"})
        self.assertEqual(v2.memory, ())
        # Boarded units cannot be attacked by stale handles; carriers expose no capacity_used.
        for stale in (h_v, h_f, h_k):
            with self.assertRaises(ValueError):
                s.step({2: [Order(_own(s, 2, "scout"), "attack", stale)], 7: [], 15: [], 29: []}, ticks=1)
        self.assertTrue(all(not hasattr(c, "capacity_used") for c in v2.visible))

        # Break 2-7 alliance; 29 unloads v29 and gathers gold7 out of 2's sight -> 2's gold7 stays stale.
        s.step({2: [Order(_own(s, 2, "scout"), "break_alliance", 7)], 7: [], 15: [], 29: [
            Order(tc29, "unload"),
            Order(tr29, "move", point=(12.5, 18.5)),
        ]}, ticks=44)
        gold7_h29 = next(r[0] for r in s.observe(29).resources if r[2] == (24.0, 15.0))
        s.step({2: [], 7: [], 15: [], 29: [
            Order(v29, "gather", gold7_h29),
            Order(tr29, "unload", point=(12.5, 17.5)),
        ]}, ticks=48)

        v2_end = s.observe(2)
        # gold7 stayed frozen at 300 in seat 2's view even though 29 gathered from it in fog.
        self.assertEqual(next(r[3] for r in v2_end.resources if r[2] == (24.0, 15.0)), 300)
        self.assertLess(next(r[3] for r in s.observe(7).resources if r[2] == (24.0, 15.0)), 300)
        # Unloaded knight reappears in seat 2's direct sight with the EXACT SAME local handle h_k.
        knight_now = next(c for c in v2_end.visible if c.owner == 29 and c.kind == "knight")
        self.assertEqual(knight_now.id, h_k)

        full, delta = _export_both(s, 2)
        self.assertEqual(expand(delta), full)
        disappeared = full["frames"][3]["changes"]["contacts_disappeared"]
        self.assertEqual({d["id"]: d["in_memory"] for d in disappeared},
                         {h_v: False, h_f: False, h_k: False})
        rediscovered = full["frames"][-1]["changes"]["contacts_rediscovered"]
        self.assertEqual([r["id"] for r in rediscovered], [h_k])

    def test_differential_hidden_production_position_resources_until_unload(self):
        """Identical start forked: hidden 29 production/move/gather/board never leak before unload."""
        left = Session.scenario(_coastal_scenario(), rules=RULES.export())
        _ally(left, 2, 7)
        _ally(left, 7, 15)
        # Break 2-7 so 2 keeps memory of coastal sites, while 29 acts entirely outside 2's sight.
        left.step({2: [Order(_own(left, 2, "scout"), "break_alliance", 7)], 7: [], 15: [], 29: []}, ticks=1)
        right = left.fork()

        v2 = _own(left, 2, "villager")
        wood2 = next(r[0] for r in left.observe(2).resources if r[1] == "wood")
        tc_far = _own(left, 29, "town_center", min_x=50)
        v_far = _own(left, 29, "villager", min_x=50)
        k_far = _own(left, 29, "knight", min_x=45)
        v_near = _own(left, 29, "villager", min_x=20)
        tr29 = _own(left, 29, "transport")
        k_shore = _own(left, 29, "knight", min_x=20)
        gold15 = next(r[0] for r in left.observe(29).resources if r[2] == (50.0, 12.0))
        gold7 = next(r[0] for r in left.observe(29).resources if r[2] == (24.0, 15.0))

        # Turn 4 (after fork): right-only hidden production (completes!), move, gather, and board.
        left.step({2: [Order(v2, "gather", wood2)], 7: [], 15: [], 29: []}, ticks=104)
        right.step({2: [Order(v2, "gather", wood2)], 7: [], 15: [], 29: [
            Order(tc_far, "train", item="villager"),
            Order(v_far, "gather", gold15),
            Order(k_far, "move", point=(49.5, 12.5)),
            Order(v_near, "gather", gold7),
            Order(k_shore, "board", tr29),
        ]}, ticks=104)
        self.assertGreater(len(right.observe(29).own), len(left.observe(29).own))
        self.assertLess(next(r[3] for r in right.observe(7).resources if r[2] == (24.0, 15.0)), 300)
        self.assertEqual(left.observe(2), right.observe(2))
        self.assertNotEqual(left.observe(7), right.observe(7))
        self.assertNotEqual(left.observe(15), right.observe(15))

        # Turn 5: tr29 sails into seat 2's direct sight (empty in left, loaded in right).
        for game in (left, right):
            game.step({2: [], 7: [], 15: [], 29: [Order(tr29, "move", point=(12.5, 18.5))]}, ticks=44)
        self.assertTrue(any(c.kind == "transport" for c in left.observe(2).visible))
        self.assertEqual(left.observe(2), right.observe(2))
        self.assertEqual(left.frame(2), right.frame(2))

        # Turn 6: first legitimate visible change -> right unloads k_shore in seat 2's sight.
        for game in (left, right):
            game.step({2: [], 7: [], 15: [], 29: [Order(tr29, "unload", point=(12.5, 17.5))]}, ticks=1)
        self.assertNotEqual(left.observe(2), right.observe(2))

        with TemporaryDirectory() as tmp:
            p_l, p_r = Path(tmp) / "l.json", Path(tmp) / "r.json"
            p_l5, p_r5 = Path(tmp) / "l5.json", Path(tmp) / "r5.json"
            left.save(p_l)
            right.save(p_r)
            trim(p_l, left.turn.index - 1).save(p_l5)
            trim(p_r, right.turn.index - 1).save(p_r5)
            for mode in ("full", "delta"):
                self.assertEqual(export_seat(p_l5, 2, mode=mode), export_seat(p_r5, 2, mode=mode))
                self.assertNotEqual(export_seat(p_l, 2, mode=mode), export_seat(p_r, 2, mode=mode))
            diff = compare(p_l, p_r)
        self.assertEqual(diff["first"]["kind"], "orders")
        self.assertEqual(diff["first"]["seat"], 29)

    def test_differential_shifted_hidden_setup_keeps_handles_until_direct_ally_sight(self):
        """Extra unseen units/nodes/stock before visible entities never shift seat 2 handles."""
        games = [Session.scenario(_coastal_scenario(hidden_variant=v), rules=RULES.export())
                 for v in (False, True)]
        for variant, game in enumerate(games):
            _ally(game, 2, 7)
            _ally(game, 7, 15)
            extra_29 = []
            if variant:
                extra_29 = [Order(_own(game, 29, "town_center", min_x=50), "train", item="villager")]
            game.step({2: [], 7: [], 15: [], 29: extra_29}, ticks=4)
        self.assertEqual(games[0].observe(2), games[1].observe(2))
        self.assertEqual(games[0].frame(2), games[1].frame(2))
        for mode in ("full", "delta"):
            self.assertEqual(_export_both(games[0], 2)[mode == "delta"],
                             _export_both(games[1], 2)[mode == "delta"])

        # First legitimate visible change: seat 2 allies directly with 15 -> reveals k29_far & gold15.
        for game in games:
            _ally(game, 2, 15)
        self.assertNotEqual(games[0].observe(2), games[1].observe(2))
        self.assertEqual(next(r[3] for r in games[0].observe(2).resources if r[2] == (50.0, 12.0)), 400)
        self.assertEqual(next(r[3] for r in games[1].observe(2).resources if r[2] == (50.0, 12.0)), 180)
        full_a, delta_a = _export_both(games[0], 2)
        full_b, delta_b = _export_both(games[1], 2)
        self.assertNotEqual(full_a, full_b)
        self.assertNotEqual(delta_a, delta_b)
        self.assertEqual(expand(delta_a), full_a)
        self.assertEqual(expand(delta_b), full_b)
        diff = compare(games[0], games[1])
        self.assertEqual(diff["first"]["scope"], "start")


if __name__ == "__main__":
    unittest.main()
