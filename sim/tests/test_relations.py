"""Isolate diplomacy and gate transitions from motion, player strategies and path caches."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import FrozenInstanceError
from itertools import product
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from sim import Grid, Order, Rules, Slot, World
from sim.model import Shot
from sim.relations import DIPLOMACY, Relations, VERBS


def setup(**config):
    rules = Rules.load(Path(__file__).resolve().parents[1] / "standard.json")
    w = World(Grid.plain(46, 24), [Slot(17), Slot(8, 0), Slot(31), Slot(2, 0)],
              rules=rules, hz=4, trace=True)
    actors = {}
    for k, x in ((2, 6), (8, 30), (17, 8), (31, 10)):
        actors[k] = w.units[w.spawn(k, "knight", (x, 9))]
    gate = w.units[w.spawn(2, "gate", (13, 11))]
    return w, Relations(dict({"locked_teams": False, "shared_vision": True}, **config)), actors, gate


def finish(w, r, n=1):
    # World calls the module at the tick boundary. These unit tests drive that hook explicitly.
    for _ in range(n):
        w.tick += 1
        r.finish(w)


def send(w, r, u, verb, target=0):
    return r.command(w, u, Order(u.id, verb, target))


def pact(w, r, actors, a=2, b=17, name="alliance"):
    if error := send(w, r, actors[a], "offer_" + name, b):
        raise AssertionError(error)
    finish(w, r)
    if error := send(w, r, actors[b], "accept_" + name, a):
        raise AssertionError(error)
    finish(w, r)


class Diplomacy(unittest.TestCase):
    def test_default_team_lock_and_self_only_sight(self):
        w, _, actors, _ = setup()
        r = Relations()
        before = r.state()
        with patch.object(w, "allied", side_effect=AssertionError("recursive World.allied")):
            self.assertTrue(r.allied(w, 2, 8))
            self.assertTrue(r.allied(w, 17, 17))
            self.assertFalse(r.partner(w, 31, 17))
            self.assertEqual(r.vision(w, 8), (8,))
            self.assertTrue(r.public(w, 2).locked_teams)
            self.assertEqual(send(w, r, actors[2], "offer_alliance", 31), "teams_locked")
            self.assertEqual(send(w, r, actors[2], "offer_truce", 31), "teams_locked")
        self.assertEqual(r.state(), before)
        self.assertEqual(VERBS, r.verbs)

    def test_validation_and_no_references_to_mutable_configuration(self):
        for config in ([], {"lock": False}, {"locked_teams": 1}, {"shared_vision": None},
                       {"truce_s": False}, {"truce_s": 0}, {"offer_s": float("nan")},
                       {"gates": "gate"}, {"gates": ["a", "a"]}, {"gates": [3]},
                       {"gates": [""]}, {"gates": [" "]}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                Relations(config)
        names = ["iron", "wood"]
        r = Relations(dict(gates=names))
        names.clear()
        self.assertEqual(r.state()["gates"], ["iron", "wood"])

    def test_invalid_commands_sources_and_targets_do_not_mutate(self):
        w, r, a, _ = setup()
        before = r.state()
        for target in (2, 0, 8, 99, -1, 17.0, "17", True):
            with self.subTest(target=target):
                self.assertTrue(send(w, r, a[2], "offer_alliance", target))
        self.assertEqual(send(w, r, a[2], "break_alliance", 8), "fixed_team")
        self.assertEqual(send(w, r, a[2], "break_alliance", 17), "no_pact")
        for verb in ("accept_alliance", "withdraw_offer", "decline_offer"):
            self.assertEqual(send(w, r, a[2], verb, 17), "no_offer")
        self.assertEqual(send(w, r, a[2], "unknown", 17), "unknown")
        self.assertTrue(send(w, r, deepcopy(a[2]), "offer_truce", 17))
        self.assertTrue(r.command(w, a[2], Order(a[8].id, "offer_alliance", 17)))
        a[2].inside = 1
        self.assertTrue(send(w, r, a[2], "offer_truce", 17))
        a[2].inside = 0
        w.players[17].defeated = True
        self.assertTrue(send(w, r, a[2], "offer_truce", 17))
        self.assertEqual(r.state(), before)
        with self.assertRaises(ValueError):
            r.public(w, 1)

    def test_invites_stay_private_and_require_prior_matching_terms(self):
        w, r, a, _ = setup(offer_s=.5)
        other = r.public(w, 8)
        self.assertEqual(send(w, r, a[2], "offer_alliance", 17), "")
        self.assertEqual(send(w, r, a[2], "offer_truce", 17), "relation_pending")
        self.assertEqual(send(w, r, a[17], "accept_alliance", 2), "no_offer")
        self.assertEqual(r.public(w, 17).incoming, ())
        self.assertFalse(r.allied(w, 17, 2))
        finish(w, r)
        self.assertEqual(r.public(w, 2).outgoing, ((17, "alliance", 3),))
        self.assertEqual(r.public(w, 17).incoming, ((2, "alliance", 3),))
        self.assertEqual(r.public(w, 8), other)
        with self.assertRaises(FrozenInstanceError):
            other.incoming = ()
        self.assertEqual(send(w, r, a[17], "accept_truce", 2), "no_offer")
        self.assertEqual(send(w, r, a[2], "offer_alliance", 17), "offer_exists")
        finish(w, r)
        self.assertEqual(send(w, r, a[17], "accept_alliance", 2), "")
        self.assertFalse(r.allied(w, 2, 17))
        finish(w, r)
        self.assertEqual(r.public(w, 2).outgoing, ())
        self.assertTrue(r.allied(w, 2, 17))
        self.assertEqual(r.public(w, 17).alliances, (2,))
        self.assertEqual(send(w, r, a[2], "offer_truce", 17), "already_paired")

    def test_failed_and_expired_offers_do_not_grant_any_rights(self):
        w, r, a, _ = setup(offer_s=.26)
        self.assertEqual(send(w, r, a[2], "offer_truce", 17), "")
        finish(w, r, 2)
        self.assertEqual(r.public(w, 17).incoming, ((2, "truce", 3),))
        finish(w, r)
        self.assertEqual(send(w, r, a[17], "accept_truce", 2), "no_offer")
        self.assertEqual(send(w, r, a[2], "offer_alliance", 17), "")
        finish(w, r)
        self.assertEqual(send(w, r, a[17], "decline_offer", 2), "")
        finish(w, r)
        self.assertFalse(r.allied(w, 2, 17))
        self.assertEqual(r.public(w, 17).incoming, ())

    def test_withdrawal_and_crossed_terms_do_not_depend_on_seat_order(self):
        for crossed in (False, True):
            results = []
            for reverse in (False, True):
                w, r, a, _ = setup()
                self.assertEqual(send(w, r, a[2], "offer_alliance", 17), "")
                if crossed:
                    self.assertEqual(send(w, r, a[17], "offer_truce", 2), "")
                finish(w, r)
                actions = [(17, "accept_alliance", 2),
                           (2, "accept_truce" if crossed else "withdraw_offer", 17)]
                for source, verb, target in (reversed(actions) if reverse else actions):
                    self.assertEqual(send(w, r, a[source], verb, target), "")
                pending = r.state()
                finish(w, r)
                self.assertFalse(r.allied(w, 2, 17))
                self.assertEqual(r.state()["offers"], [])
                results.append((pending, r.state(), w.events))
            self.assertEqual(*results)

    def test_direct_partner_graph_has_no_transitive_sight_or_victory(self):
        w, r, a, _ = setup()
        pact(w, r, a)
        pact(w, r, a, 17, 31)
        self.assertEqual(r.vision(w, 2), (2, 8, 17))
        self.assertEqual(r.vision(w, 8), (2, 8))
        self.assertEqual(r.vision(w, 17), (2, 17, 31))
        self.assertFalse(r.allied(w, 2, 31))
        self.assertFalse(r.allied(w, 8, 17))
        self.assertEqual({p.slot.side for p in w.players.values()}, {0, -17, -31})
        w.players[17].defeated = True
        finish(w, r)
        self.assertEqual(r.vision(w, 17), (17,))
        self.assertEqual(r.vision(w, 2), (2, 8))
        self.assertFalse(r.allied(w, 2, 17))
        self.assertFalse(r.allied(w, 31, 17))

    def test_unanimous_peace_across_two_living_sides_does_not_award_victory(self):
        w = World(Grid.plain(40, 18), [Slot(2, 9), Slot(8, 9), Slot(17)], victory="last_standing")
        a = {k: w.units[w.spawn(k, "militia", (x, 9))] for k, x in ((2, 4), (8, 12), (17, 32))}
        r = Relations({"locked_teams": False})
        pact(w, r, a)
        pact(w, r, a, 8, 17)
        with patch.object(w, "allied", side_effect=lambda x, y: r.allied(w, x, y)):
            self.assertTrue(all(w.allied(x, y) for x, y in product(a, repeat=2)))
            w.step()
            self.assertIsNone(w.outcome)
            w.kill(a[17], 0)
            w.step()
            self.assertEqual(w.outcome["status"], "win")
            self.assertEqual(set(w.outcome["winners"]), {2, 8})

    def test_each_pair_of_actions_commutes_across_seats(self):
        # Nine possible actions per side (including no input), nine invitation combinations
        # and both kinds of active pact. Never resolve a conflict using the lower seat ID.
        terms = (None, "alliance", "truce")
        actions = [None, *sorted(DIPLOMACY)]
        combinations = [*product(terms, terms), ("active", "alliance"), ("active", "truce")]
        for setup_a, setup_b in combinations:
            w, initial, actors, _ = setup()
            if setup_a == "active":
                pact(w, initial, actors, name=setup_b)
            else:
                for source, target, term in ((2, 17, setup_a), (17, 2, setup_b)):
                    if term:
                        self.assertEqual(send(w, initial, actors[source], "offer_" + term, target), "")
                finish(w, initial)
            start = w.tick
            for x, y in product(actions, repeat=2):
                results = []
                for first, second in ((2, 17), (17, 2)):
                    r = deepcopy(initial)
                    w.tick = start
                    w.events.clear()
                    receipts = {}
                    for source, peer in ((first, second), (second, first)):
                        verb = x if source == 2 else y
                        if verb:
                            receipts[source] = send(w, r, actors[source], verb, peer)
                    finish(w, r)
                    state = r.state()
                    self.assertFalse(state["pacts"] and state["offers"])
                    self.assertEqual(r.allied(w, 2, 17), r.allied(w, 17, 2))
                    self.assertEqual(r.partner(w, 2, 17), 2 in r.vision(w, 17))
                    results.append((receipts, state, list(w.events)))
                self.assertEqual(*results, msg=repr((setup_a, setup_b, x, y)))

    def test_truce_is_protection_only_and_expires_after_exact_duration(self):
        w, r, a, gate = setup(truce_s=.5)
        pact(w, r, a, name="truce")
        self.assertEqual(r.public(w, 17).truces, ((2, 4),))
        self.assertTrue(r.allied(w, 17, 2))
        self.assertFalse(r.partner(w, 17, 2))
        self.assertEqual(r.vision(w, 2), (2, 8))
        self.assertEqual(send(w, r, gate, "gate_allow", 17), "not_partner")
        finish(w, r)
        self.assertTrue(r.allied(w, 2, 17))
        finish(w, r)
        self.assertFalse(r.allied(w, 2, 17))
        self.assertEqual(r.public(w, 2).truces, ())
        pact(w, r, a, name="truce")
        self.assertEqual(send(w, r, a[2], "break_truce", 17), "")
        finish(w, r)
        self.assertFalse(r.allied(w, 17, 2))

    def test_cease_fire_preserves_unrelated_attacks_assault_destinations_and_released_shots(self):
        for name in ("alliance", "truce"):
            w, r, a, _ = setup()
            direct, assault = a[2], a[17]
            direct.assign(Order(direct.id, "attack", assault.id))
            assault.assign(Order(assault.id, "assault", point=(3, 2)))
            a[8].assign(Order(a[8].id, "attack", assault.id))
            for u, target in ((direct, assault), (assault, direct)):
                u.focus = u.aiming = target.id
                u.windup, u.ready = 4, 19
                u.path = [target.pos]
                u.last_target = target.pos
            shot = Shot(5, direct.id, 2, "knight", assault.id, 4, assault.pos, -1)
            w.shots.append(shot)
            pact(w, r, a, name=name)
            self.assertEqual(direct.order.verb, "idle")
            self.assertEqual(assault.order, Order(assault.id, "assault", point=(3, 2)))
            self.assertEqual(a[8].order.verb, "attack")
            for u in (direct, assault):
                self.assertEqual((u.focus, u.aiming, u.windup, u.path, u.last_target), (0, 0, 0, [], None))
                self.assertEqual(u.ready, 19)
            self.assertEqual(w.shots, [shot])

    def test_pending_issuer_death_and_independent_snapshot_state(self):
        w, r, a, gate = setup()
        self.assertEqual(send(w, r, a[2], "offer_truce", 17), "")
        self.assertEqual(send(w, r, gate, "gate_lock"), "")
        saved = r.state()
        self.assertEqual(json.loads(json.dumps(saved)), saved)
        clone = deepcopy(r)
        saved["pending"].clear()
        saved["controls"].clear()
        self.assertNotEqual(r.state(), saved)
        r.on_death(w, a[2])
        r.on_death(w, gate)
        finish(w, r)
        self.assertFalse(r.public(w, 17).incoming)
        clone.finish(w)
        self.assertEqual(clone.public(w, 17).incoming[0][0], 2)
        self.assertTrue(r.passable(w, 2, gate))
        self.assertFalse(clone.passable(w, 2, gate))


class GatePermissions(unittest.TestCase):
    def test_owner_and_named_allies_only_lock_and_restore_underlying_permissions(self):
        w, r, a, gate = setup()
        pact(w, r, a)
        self.assertTrue(r.passable(w, 2, gate.id))
        self.assertFalse(r.passable(w, 17, gate))
        self.assertFalse(r.passable(w, 8, gate))
        self.assertEqual(send(w, r, gate, "gate_allow", 31), "not_partner")
        for owner in (17, 8):
            self.assertEqual(send(w, r, gate, "gate_allow", owner), "")
            self.assertEqual(send(w, r, gate, "gate_lock"), "gate_pending")
            self.assertFalse(r.passable(w, owner, gate))
            finish(w, r)
            self.assertTrue(r.passable(w, owner, gate.id))
        self.assertEqual(r.public(w, 2).gates, ((gate.id, False, (8, 17)),))
        self.assertEqual(r.public(w, 8).gates, ())
        self.assertEqual(send(w, r, gate, "gate_lock"), "")
        finish(w, r)
        self.assertTrue(all(not r.passable(w, k, gate.id) for k in w.players))
        self.assertEqual(send(w, r, gate, "gate_lock"), "unchanged_gate")
        self.assertEqual(send(w, r, gate, "gate_revoke", 8), "")
        finish(w, r)
        self.assertEqual(send(w, r, gate, "gate_unlock"), "")
        finish(w, r)
        self.assertTrue(r.passable(w, 2, gate))
        self.assertTrue(r.passable(w, 17, gate))
        self.assertFalse(r.passable(w, 8, gate))
        self.assertFalse(r.passable(w, 31, gate))

    def test_break_or_simultaneous_cancellation_never_reopens_on_realliance(self):
        for committed in (False, True):
            w, r, a, gate = setup()
            pact(w, r, a)
            self.assertEqual(send(w, r, gate, "gate_allow", 17), "")
            if committed:
                finish(w, r)
            self.assertEqual(r.passable(w, 17, gate), committed)
            self.assertEqual(send(w, r, a[17], "break_alliance", 2), "")
            finish(w, r)
            self.assertEqual(r.state()["access"], [])
            self.assertFalse(r.passable(w, 17, gate))
            pact(w, r, a)
            self.assertFalse(r.passable(w, 17, gate))

    def test_non_gates_unfinished_foreign_and_destroyed_gates_cannot_be_controlled(self):
        w, r, a, gate = setup()
        plan = w.units[w.spawn(2, "gate", (18, 11), foundation=True)]
        self.assertFalse(r.passable(w, 2, plan))
        self.assertTrue(send(w, r, plan, "gate_allow", 8))
        self.assertTrue(r.command(w, gate, Order(a[17].id, "gate_lock")))
        self.assertTrue(send(w, r, gate, "gate_lock", 8))
        self.assertTrue(send(w, r, a[2], "gate_lock"))
        for host in (None, True, -1, a[2], deepcopy(gate)):
            self.assertFalse(r.passable(w, 2, host))
        self.assertEqual(send(w, r, gate, "gate_allow", 8), "")
        finish(w, r)
        self.assertEqual(send(w, r, gate, "gate_lock"), "")
        finish(w, r)
        self.assertEqual(send(w, r, gate, "gate_unlock"), "")
        w.kill(gate, a[31].id)
        r.on_death(w, gate)
        finish(w, r)
        for key in ("access", "locked", "controls"):
            self.assertEqual(r.state()[key], [])
        self.assertFalse(r.passable(w, 2, gate.id))

    def test_alternate_structure_names_are_data_driven(self):
        w, _, a, gate = setup()
        house = w.spawn(2, "house", (21, 11))
        farm = w.spawn(2, "farm", (25, 11))
        r = Relations(dict(gates=["house", "knight", "farm"]))
        self.assertTrue(r.passable(w, 2, house))
        self.assertFalse(r.passable(w, 2, farm))
        self.assertFalse(r.passable(w, 2, a[2]))
        self.assertFalse(r.passable(w, 2, gate))
        self.assertFalse(Relations({"gates": []}).passable(w, 2, gate))


if __name__ == "__main__":
    unittest.main()
