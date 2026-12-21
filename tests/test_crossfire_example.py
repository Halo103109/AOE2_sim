"""Offline tests for the replayable crossfire and aura scenario example."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import unittest

from sim import Rules, scenario, viewer
from sim.economy import audit
from sim.projectiles import Flight
from sim.viewer.__main__ import generate, parser

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "crossfire.json"


def _doc() -> dict:
    return json.loads(EXAMPLE.read_text(encoding="utf8"))


def _step_all(world):
    flight_ticks, modes_at_1s = 0, set()
    while world.tick < world.limit and world.outcome is None:
        world.step()
        flight_ticks += any(isinstance(s, Flight) for s in world.shots)
        if world.tick % world.hz == 0 and world.systems and world.systems.projectiles:
            modes_at_1s.update(
                cfg.mode for s in world.shots
                if (cfg := world.systems.projectiles.weapon(s.kind)) is not None
            )
    return flight_ticks, modes_at_1s


def _fire_ticks(world, kind: str) -> list[int]:
    actors = {e["actor"] for e in world.events if e["event"] == "spawn" and e["kind_name"] == kind}
    return [e["tick"] for e in world.events if e["event"] == "fire" and e["actor"] in actors]


class CrossfireExampleTests(unittest.TestCase):
    def test_schema_scale_builtin_reference_and_legacy_baseline(self):
        raw = EXAMPLE.read_bytes()
        self.assertLess(len(raw), 4096)
        doc = json.loads(raw.decode("utf8"))
        self.assertEqual((doc["schema"], doc["hz"]), ("sim.scenario.v1", 10))
        self.assertTrue(doc["limit_s"] <= 20 and len(doc["units"]) <= 16 and len(doc["slots"]) >= 3)
        self.assertEqual(set(doc["systems"]), {"timing", "auras", "volley", "projectiles", "battlefield"})
        self.assertEqual(scenario.reset(EXAMPLE).rules.fingerprint, Rules.load().fingerprint)

        # Stripping optional systems preserves the legacy engine and events unchanged.
        legacy_doc = deepcopy(doc)
        legacy_doc.pop("systems")
        legacy = scenario.reset(legacy_doc)
        self.assertIsNone(legacy.systems)
        _step_all(legacy)
        audit(legacy)
        tower_ids = {e["actor"] for e in legacy.events if e["event"] == "spawn" and e["kind_name"] == "tower"}
        self.assertEqual({e["shots"] for e in legacy.events if e["event"] == "fire" and e["actor"] in tower_ids}, {2})
        self.assertFalse({"launch", "impact", "regen"} & legacy.counts.keys())

    def test_combat_mechanics_and_inflight_viewer_windows(self):
        doc = _doc()
        world = scenario.reset(EXAMPLE)
        meta = {u.id: (u.owner, u.kind) for u in world.units.values()}

        # Visible friendly aura buffs own and partner seats only, and is seen by enemies.
        teams = {s["id"]: s.get("team") for s in doc["slots"]}
        source_owner = next(u["owner"] for u in doc["units"] if u["kind"] == "scout")
        allied_seats = {sid for sid, team in teams.items() if team == teams[source_owner]}
        enemy_seats = set(teams) - allied_seats
        buffed_owners = {meta[uid][0] for uid in world.systems.auras.counts(world)}
        self.assertEqual(buffed_owners, allied_seats)
        for enemy in enemy_seats:
            self.assertIn("scout", {c.kind for c in world.observe(enemy).visible})

        flight_ticks, modes_at_1s = _step_all(world)
        audit(world)
        self.assertGreaterEqual(flight_ticks, 60)
        self.assertEqual(modes_at_1s, {"line", "pierce", "ground"})

        # Fractional-tick timing avoids per-shot ceil drift vs running without timing.
        xbow_ticks = _fire_ticks(world, "crossbowman")
        self.assertGreater(len({b - a for a, b in zip(xbow_ticks, xbow_ticks[1:])}), 1)
        self.assertTrue(any("/" in row[2] for row in world.systems.timing.state()))
        no_timing = deepcopy(doc)
        no_timing["systems"].pop("timing")
        w_nt = scenario.reset(no_timing)
        _step_all(w_nt)
        self.assertLess(xbow_ticks[-1], _fire_ticks(w_nt, "crossbowman")[-1])
        self.assertGreater(len(_fire_ticks(world, "elite_skirmisher")), len(_fire_ticks(w_nt, "elite_skirmisher")))

        # Garrisoned tower volley fires 4 arrows; aura regen heals only allied seats.
        tower_ids = {uid for uid, (_, kind) in meta.items() if kind == "tower"}
        volleys = [e["shots"] for e in world.events if e["event"] == "fire" and e["actor"] in tower_ids]
        self.assertTrue(volleys and all(n == 4 for n in volleys))
        regens = [e for e in world.events if e["event"] == "regen"]
        self.assertTrue(regens and all(meta[e["actor"]][0] in allied_seats for e in regens))

        # Direct incidental hit (line), multi-hit penetration (pierce), and ground + battlefield splash.
        impacts = [e for e in world.events if e["event"] == "impact"]
        self.assertTrue(any(e["mode"] == "line" and e["result"] == "indirect"
                            and e["target"] not in (None, e["intended"]) for e in impacts))
        pierce_hits = {}
        for e in impacts:
            if e["mode"] == "pierce" and e["target"] is not None:
                pierce_hits.setdefault(e["missile"], set()).add(e["target"])
        self.assertTrue(any(len(targets) >= 2 for targets in pierce_hits.values()))

        ram_id = next(uid for uid, (_, kind) in meta.items() if kind == "ram")
        ground = [e for e in impacts if e["mode"] == "ground"]
        splashes = [e for e in ground if e["splash"] and e["radius"] > 0]
        self.assertTrue(splashes)
        self.assertFalse(any(e["target"] == ram_id for e in ground))
        splash_targets = {tid for e in splashes for tid, _ in e["splash"]}
        self.assertTrue(any(e["event"] == "damage" and e["target"] in splash_targets for e in world.events))

    def test_determinism_and_midflight_fork(self):
        first, second = scenario.reset(EXAMPLE), scenario.reset(EXAMPLE)
        _step_all(first)
        _step_all(second)
        self.assertEqual((first.checksum(), first.result(), first.events),
                         (second.checksum(), second.result(), second.events))

        mid = scenario.reset(EXAMPLE)
        mid.advance(until=3.0)
        self.assertTrue(mid.shots)
        branch = mid.fork()
        _step_all(mid)
        _step_all(branch)
        self.assertEqual((mid.checksum(), mid.events), (branch.checksum(), branch.events))
        self.assertEqual(mid.checksum(), first.checksum())

    def test_viewer_path_determinism_and_seat_isolation(self):
        cli = parser()
        args = cli.parse_args(["scenario", str(EXAMPLE), "--interval", "0.5", "--highlights", "--output", "out.html"])
        rec_a, rec_b = generate(args), generate(args)
        self.assertEqual(rec_a, rec_b)
        self.assertEqual((rec_a["schema"], rec_a["hz"], rec_a["rules"]),
                         ("sim.viewer.v1", 10, Rules.load().fingerprint))
        self.assertTrue(rec_a["markers"])
        self.assertGreater(sum(s["fallen"] for s in rec_a["frames"][-1]["views"]["ref"]["stats"]), 0)
        page_a, page_b = viewer.render(rec_a), viewer.render(rec_b)
        self.assertEqual(page_a, page_b)
        self.assertIn("sim.viewer.v1", page_a)

        full = generate(cli.parse_args(["scenario", str(EXAMPLE), "--interval", "1", "--output", "f.html"]))
        for seat in (s["id"] for s in _doc()["slots"]):
            solo = generate(cli.parse_args(["scenario", str(EXAMPLE), "--interval", "1", "--seat", str(seat), "--output", "s.html"]))
            self.assertEqual(len(solo["frames"]), len(full["frames"]))
            for sf, ff in zip(solo["frames"], full["frames"], strict=True):
                self.assertEqual(set(sf["views"]), {str(seat)})
                self.assertEqual(sf["views"][str(seat)], ff["views"][str(seat)])
            self.assertIn("sim.viewer.v1", viewer.render(solo))

    def test_boundary_degradation_and_failure_cases(self):
        doc = _doc()
        no_aura = deepcopy(doc)
        no_aura["units"] = [u for u in no_aura["units"] if u["label"] != "banner_scout"]
        w_plain = scenario.reset(no_aura)
        self.assertEqual(w_plain.systems.auras.counts(w_plain), {})
        _step_all(w_plain)
        self.assertEqual(w_plain.counts.get("regen", 0), 0)
        ticks = _fire_ticks(w_plain, "crossbowman")
        self.assertEqual({b - a for a, b in zip(ticks, ticks[1:])}, {20})

        extra = deepcopy(doc)
        extra["slots"].append({"id": 23, "age": 3})
        extra["units"].append({"label": "observer", "owner": 23, "kind": "villager", "pos": [1.5, 12.5]})
        w_extra = scenario.reset(extra)
        _step_all(w_extra)
        self.assertEqual(len(w_extra.players), len(doc["slots"]) + 1)

        for mutate in (
            lambda d: d["systems"]["battlefield"]["weapons"].__setitem__("crossbowman", {"radius": 1.2}),
            lambda d: d.__setitem__("schema", "sim.scenario.v99"),
            lambda d: d["systems"].__setitem__("nonexistent", {}),
        ):
            bad = deepcopy(doc)
            mutate(bad)
            with self.assertRaises(ValueError):
                scenario.reset(bad)

        with self.assertRaises(ValueError):
            generate(parser().parse_args(["scenario", str(EXAMPLE), "--seat", "7", "--highlights", "--output", "x.html"]))


if __name__ == "__main__":
    unittest.main()
