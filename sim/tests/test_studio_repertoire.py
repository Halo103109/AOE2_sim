"""Every mobile type stands, moves and does its real deeds on real worlds. Public stand-in data."""
from __future__ import annotations

from contextlib import nullcontext
from math import hypot
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim.studio.activity import ACTS, HANDOVER, WORK
from sim.studio.battle import Battle
from sim.studio.branch import _CLASSES, freeze, restore
from sim.studio.repertoire import deeds
from sim.tests import studio_standin as standin
from sim.tests.studio_roster import CEASE, LEG, SCENES, STILL, Script, roster

ROOT = Path(__file__).resolve().parents[2]
TICKS = dict(parade=40, fight=60, economy=240, service=100, pace=40, recall=60)
CONTACT = {"id", "owner", "kind", "pos", "hp", "size", "group", "finished"}


class Run:
    """One scene, every tick, seen by the referee and by each seat."""
    def __init__(self, name, ticks=None, watched=True):
        form, self.ids = SCENES[name]().open()
        self.battle, self.world, self.rows, self.seats = Battle(form), form.world, [], []
        self.stock = []
        names = {f"u{uid}": role for role, uid in self.ids.items()}
        with nullcontext() if watched else patch("sim.studio.battle.witness", lambda w, tracks: nullcontext()):
            for _ in range(ticks or TICKS[name]):
                self.battle.advance(1)
                assert not self.battle.error, self.battle.error
                if watched:
                    frame = self.battle.snapshot()
                    self.rows.append({names[u["id"]]: u for u in frame["units"] if u["id"] in names})
                    self.seats.append({k: self.battle.snapshot(k) for k in self.world.players})
                    self.stock.append({n.id: n.amount for n in self.world.nodes.values()})

    def acts(self, role):
        """Distinct consecutive deeds."""
        out = []
        for row in self.rows:
            if role in row and (not out or out[-1] != row[role]["act"]):
                out.append(row[role]["act"])
        return out

    def ticks(self, role, *acts):
        return {i for i, row in enumerate(self.rows, 1) if role in row and row[role]["act"] in acts}

    def events(self, kind, role=None):
        return {e["tick"] for e in self.world.events
                if e["event"] == kind and (role is None or e["actor"] == self.ids[role])}


class Roster(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with standin.pinned():
            cls.runs = {name: Run(name) for name in SCENES}
            cls.rules = standin.RULES
            cls.deeds = deeds(cls.rules, standin.BOOK["systems"])

    def setUp(self):
        self.enterContext(standin.pinned())

    def test_the_scenes_cover_every_mobile_type_and_every_deed_it_has(self):
        shown = {}
        for run in self.runs.values():
            for row in run.rows:
                for u in row.values():
                    shown.setdefault(u["kind"], set()).add(u["act"])
        self.assertEqual(set(self.deeds), set(roster(self.rules)))
        for kind, acts in self.deeds.items():
            with self.subTest(kind=kind):
                self.assertLessEqual({"idle", "walk", *acts}, shown[kind])
                self.assertLessEqual(set(acts), {*WORK, *HANDOVER, "strike"})
        # The engine has no conversion and no packing, so nothing may claim them.
        self.assertFalse({"convert", "pack"} & set(ACTS))

    def test_every_type_stands_walks_in_eight_headings_and_stands_again(self):
        run = self.runs["parade"]
        for kind in self.deeds:
            with self.subTest(kind=kind):
                rows = [row[kind] for row in run.rows]
                self.assertEqual({(u["act"], u.get("face")) for u in rows[:STILL]}, {("idle", None)})
                for face in range(8):
                    leg = rows[STILL + LEG * face:STILL + LEG * (face + 1)]
                    self.assertEqual((leg[0]["act"], leg[0]["face"]), ("walk", face))
                    for a, b in zip(rows[STILL + LEG * face - 1:], leg):
                        self.assertEqual(b["act"] == "walk", hypot(b["pos"][0] - a["pos"][0], b["pos"][1] - a["pos"][1]) > 1e-4)
                self.assertEqual({(u["act"], u["face"]) for u in rows[STILL + LEG * 8:]}, {("idle", 7)})

    def test_a_blow_is_shown_exactly_when_it_is_struck_and_never_after_the_order_ends(self):
        run = self.runs["fight"]
        fighters = [k for k, acts in self.deeds.items() if "strike" in acts]
        self.assertGreater(len(fighters), 15)
        for kind in fighters:
            with self.subTest(kind=kind):
                fired = run.events("fire", kind)
                self.assertEqual(run.ticks(kind, "strike"), fired)
                self.assertTrue(fired)
                aims = run.ticks(kind, "aim")
                self.assertFalse(aims & fired)
                self.assertEqual(bool(aims), self.rules.types[kind].windup > 0)
                self.assertLessEqual(max(fired), CEASE)
                late = [row[kind] for row in run.rows[CEASE:]]
                self.assertEqual({u["act"] for u in late}, {"idle"})
                self.assertEqual({u["face"] for u in late}, {run.rows[CEASE - 1][kind]["face"]})

    def test_a_villager_without_a_camp_waits_full_and_goes_on_when_it_is_built(self):
        run = self.runs["economy"]
        acts = run.acts("cutter")
        self.assertEqual(acts[acts.index("chop"):][:6], ["chop", "wait", "return", "unload", "walk", "chop"])
        waiting = [i for i, row in enumerate(run.rows) if row["cutter"].get("why") == "no_depot"]
        self.assertGreater(len(waiting), 60)
        self.assertEqual({(run.rows[i]["cutter"]["act"], run.rows[i]["cutter"]["carrying"], run.rows[i]["cutter"]["order"],
                           run.stock[i][run.ids["oak"]]) for i in waiting}, {("wait", 10, "gather", 390)})
        built = min(run.events("constructed"))
        self.assertLess(waiting[-1], max(run.events("constructed")))
        self.assertGreater(min(run.ticks("cutter", "return")), built)
        # The amount left in the tree falls only on ticks that show the axe.
        for i in range(1, len(run.rows)):
            if run.stock[i][run.ids["oak"]] < run.stock[i - 1][run.ids["oak"]]:
                self.assertEqual(run.rows[i]["cutter"]["act"], "chop")

    def test_a_shut_in_villager_waits_with_its_load(self):
        run = self.runs["economy"]
        late = [(row["prisoner"]["act"], row["prisoner"].get("why"), row["prisoner"]["carrying"]) for row in run.rows[70:]]
        self.assertEqual(set(late), {("wait", "depot", 10)})
        self.assertEqual(run.stock[-1][run.ids["elm"]], 390)

    def test_work_is_named_by_what_is_worked_on(self):
        run = self.runs["economy"]
        for role, act, goods in (("forager", "forage", "food"), ("hunter", "hunt", "food"), ("miner", "mine", "gold"),
                                 ("quarrier", "mine", "stone"), ("angler", "fish", "food"), ("farmer", "farm", "food"), ("boat", "fish", "food")):
            with self.subTest(role=role):
                acts = run.acts(role)
                at = acts.index(act)
                self.assertEqual(acts[at:at + 5], [act, "return", "unload", "walk", act])
                homeward = [row[role] for row in run.rows if row[role]["act"] == "return"]
                self.assertEqual({u["cargo"] for u in homeward}, {goods})
                self.assertTrue(all(u["carrying"] for u in homeward))
                self.assertEqual(run.ticks(role, "unload"), run.events("delivery", role))
        self.assertEqual(run.acts("mender")[-2:], ["repair", "idle"])
        self.assertEqual(run.acts("mason"), ["idle", "walk", "build", "idle"])

    def test_traders_carry_gold_only_between_loading_and_payment(self):
        run = self.runs["service"]
        for role in ("cart", "cog"):
            with self.subTest(role=role):
                self.assertEqual(run.acts(role)[:5], ["walk", "load", "return", "unload", "walk"])
                self.assertEqual(run.ticks(role, "load"), run.events("trade_loaded", role))
                self.assertEqual(run.ticks(role, "unload"), run.events("trade_delivered", role))
                for row in run.rows:
                    laden = row[role]["act"] in ("load", "return")
                    self.assertEqual((row[role]["cargo"], row[role]["carrying"] > 0), ("gold", True) if laden else ("", False))

    def test_a_ferry_takes_and_lands_passengers(self):
        run = self.runs["service"]
        self.assertEqual(run.acts("ferry"), ["idle", "board", "idle", "walk", "idle", "land", "idle"])
        self.assertEqual(run.ticks("ferry", "board"), run.events("boarded"))
        landed = run.events("unloaded")      # an order between two ticks: shown with the next one
        self.assertEqual(run.ticks("ferry", "land"), {t + 1 for t in landed})
        self.assertEqual({row["ferry"]["crew"] for row in run.rows[6:40]}, {2})
        self.assertTrue(all("rider" not in row for row in run.rows[6:40]))
        self.assertEqual(run.rows[-1]["rider"]["act"], "idle")

    def test_a_monk_heals_and_carries_a_relic(self):
        run = self.runs["service"]
        self.assertEqual(run.acts("healer"), ["idle", "walk", "heal", "idle"])
        self.assertEqual(run.ticks("healer", "heal"), run.events("heal", "healer"))
        self.assertEqual(run.acts("pilgrim"), ["walk", "take", "idle", "return", "store", "idle"])
        carried = [i for i, row in enumerate(run.rows, 1) if row["pilgrim"]["cargo"] == "relic"]
        self.assertEqual((min(carried), max(carried) + 1), (min(run.events("relic_taken")), min(run.events("relic_stored"))))

    def test_a_contact_says_nothing_about_work_load_or_reasons(self):
        seen = set()
        for run in self.runs.values():
            for both in run.seats:
                for seat, frame in both.items():
                    for u in frame["units"]:
                        if u["owner"] != str(seat):
                            self.assertEqual(u.keys(), CONTACT)
                            seen.add(u["kind"])
                    self.assertTrue(all(f["owner"] == str(seat) for f in frame.get("fallen", ())))
        self.assertGreaterEqual(seen, {"knight", "archer", "ram", "galley"})

    def test_the_same_run_without_a_witness_has_the_same_states_and_events(self):
        for name, run in self.runs.items():
            with self.subTest(scene=name):
                plain = Run(name, watched=False)
                self.assertEqual(run.world.checksum(), plain.world.checksum())
                self.assertEqual(run.world.events, plain.world.events)

    def test_the_dead_are_shown_to_their_own_seat_for_a_second(self):
        def start():
            stage = SCENES["fight"]()
            stage.put("victim", 2, "archer", 30.5, 28.5, hp=1)
            stage.put("killer", 1, "archer", 27.5, 28.5)
            stage.order(1, "victim", "move", step=(0, 1))
            stage.order(3, "killer", "attack", "victim")
            form, ids = stage.open()
            return Battle(form), ids
        self.enterContext(patch.dict(_CLASSES, {"tests.Script": Script}))
        battle, ids = start()
        w, victim = battle.world, ids["victim"]
        while victim in w.units:
            before = next(u for u in battle.snapshot()["units"] if u["id"] == f"u{victim}")
            battle.advance(1)
            self.assertLess(w.tick, 30)
        died = w.tick
        row = dict(id=f"u{victim}", owner="2", kind="archer", size=0, group="archer", tick=died,
                   pos=before["pos"], face=before["face"])
        self.assertEqual(battle.snapshot()["fallen"], [row])
        self.assertEqual(battle.snapshot(2)["fallen"], [row])
        self.assertNotIn("fallen", battle.snapshot(1))
        json.dumps(battle.snapshot())
        while w.tick <= died + w.hz:
            self.assertEqual("fallen" in battle.snapshot(), True)
            battle.advance(1)
        self.assertNotIn("fallen", battle.snapshot())

    def test_a_restore_point_keeps_loads_reasons_and_passengers(self):
        self.enterContext(patch.dict(_CLASSES, {"tests.Script": Script}))
        for name, at, more in (("service", 30, 14), ("economy", 80, 4)):
            with self.subTest(scene=name):
                def start():
                    return Battle(SCENES[name]().open()[0])
                battle = start()
                battle.advance(at)
                copy = restore(freeze(battle), start())
                self.assertEqual(copy.snapshot(), battle.snapshot())
                battle.advance(more)
                copy.advance(more)
                self.assertEqual(copy.error, "")
                self.assertEqual(copy.snapshot(), battle.snapshot())


class Headless(unittest.TestCase):
    def test_a_batch_match_never_loads_studio_or_writes_for_it(self):
        job = dict(schema="sim.batch.v1", jobs=[dict(id="a", mode="match", seed=41, reverse=False, book=standin.BOOK, config=dict(
            teams=[None, None], ages=[1, 1], civs=["", ""], strategies=["balanced", "rush"], terrain="open",
            stock=None, limit_s=20, spacing=40, cap=80, hz=2, interval=3))])
        code = ("import runpy, sys\nwrote = []\n"
                "sys.addaudithook(lambda e, a: wrote.append(str(a[0])) if e == 'open' and isinstance(a[1], str)"
                " and set(a[1]) & set('wax+') else None)\n"
                "try:\n    runpy.run_module('sim.batch', run_name='__main__', alter_sys=True)\n"
                "except SystemExit as stop:\n    assert not stop.code, stop.code\n"
                "print([m for m in sys.modules if m.startswith('sim.studio')], wrote, file=sys.stderr)\n")
        with TemporaryDirectory() as folder:
            file = Path(folder) / "jobs.json"
            file.write_text(json.dumps(job), encoding="utf8")
            done = subprocess.run([sys.executable, "-B", "-c", code, str(file), "--stdout-only", "--rules",
                                   str(ROOT / "sim" / "standard.json")], cwd=ROOT, capture_output=True, encoding="utf8", timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stderr.strip().splitlines()[-1], "[] []")
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["jobs.json"])
        self.assertTrue(done.stdout.strip())


if __name__ == "__main__":
    unittest.main()
