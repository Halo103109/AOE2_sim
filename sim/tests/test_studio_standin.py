"""Studio service against sim.batch on PUBLIC STAND-IN data. This does not verify Build 188329.

See sim/tests/studio_standin.py. Joint, Live and Transport keep requiring the real
conversion, because they assert its contents. A pass here never replaces them.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from sim.rules import digest
from sim.tests import studio_standin as standin
from sim.tests.test_studio_parity import EXTRA, STANDARD, compare_service, environment, server

MODULE = "sim.tests.studio_standin"
MECHANICS = dict(match=digest(standin.BOOK), arena=digest(standin.SYSTEMS))


def match_cases():
    """(name, form, headless config). Teams, ages, civilizations, plans and stock all differ."""
    for terrain, stock, seats in (
            ("open", None, [(1, 1, "cavalry", "rush"), (1, 2, "", "balanced"), (2, 3, "agrarian", "boom")]),
            ("coast", [900, 800, 700, 600], [(None, 3, "maritime", "balanced"), (None, 2, "", "rush")]),
            ("islands", [500, 900, 300, 200], [(None, 2, "maritime", "boom"), (None, 3, "cavalry", "balanced")])):
        team, age, civ, plan = map(list, zip(*seats))
        yield (terrain, dict(terrain=terrain, stock=stock, limit_s=8, spacing=40, cap=80, seats=[
                   dict(team=t, age=a, civ=c, strategy=p) for t, a, c, p in seats]),
               dict(teams=team, ages=age, civs=civ, strategies=plan, terrain=terrain, stock=stock,
                    limit_s=8, spacing=40, cap=80, hz=2, interval=3))


def arena_cases():
    land = ["." * 30] * 18
    ridge = [("." * 13 + "##" + "." * 15) if y not in (8, 9, 10) else "." * 30 for y in range(18)]
    shore = ["." * (14 + y // 6) + "~" * (16 - y // 6) for y in range(18)]
    for name, victory, rows, seats, units in (
            ("ridge", "last_standing", ridge,
             [dict(team=1, civ="cavalry", techs=["forging"], formation="line"),
              dict(team=1, tactic="kite", age=3), dict(team=2, tactic="focus", civ="agrarian")],
             [(1, dict(kind="knight", pos=[5, 8], hp=40)), (1, dict(kind="knight", pos=[5, 10])),
              (2, dict(kind="crossbowman", pos=[7, 12])),
              (3, dict(kind="skirmisher", pos=[22, 9])), (3, dict(kind="spearman", pos=[20, 7], hp=11))]),
            ("shore", "conquest", shore,
             [dict(team=None, tactic="guard", techs=["fletching"]), dict(team=None, civ="maritime")],
             [(1, dict(kind="tower", pos=[10, 9], garrison=3)), (1, dict(kind="archer", pos=[8, 6])),
              (2, dict(kind="galley", pos=[21, 9])), (2, dict(kind="galley", pos=[23, 5]))]),
            ("field", "sandbox", land,
             [dict(team=1, formation="box"), dict(team=2, formation="staggered", tactic="focus")],
             [(1, dict(kind="archer", pos=[6, y])) for y in (6, 8, 10)]
             + [(2, dict(kind="elite_skirmisher", pos=[17, y])) for y in (7, 9)])):
        native = []
        for k, seat in enumerate(seats, 1):
            native.append(dict(dict(age=4, civ="", techs=[], tactic="charge"), **seat, id=k,
                               units=[u for owner, u in units if owner == k]))
        yield (name, dict(rows=rows, victory=victory, limit_s=10, seats=seats,
                          units=[dict(u, owner=owner) for owner, u in units]),
               dict(map=dict(terrain="custom", rows=rows), hz=4, interval=1, limit_s=10, victory=victory,
                    seats=native, systems=standin.SYSTEMS))


def pairs():
    for mode, headless, cases in (("match", "match", match_cases), ("arena", "armies", arena_cases)):
        for name, form, config in cases():
            for reverse in (False, True):
                common = dict(seed=41, reverse=reverse)
                job = dict(common, id=f"{mode}-{name}-{int(reverse)}", mode=headless, config=config)
                if mode == "match":
                    job["book"] = standin.BOOK
                yield dict(common, mode=mode, **form), job


def batch(folder, jobs):
    """The unmodified batch command with explicit public inputs. No digest is replaced here."""
    file = folder / "jobs.json"
    file.write_text(json.dumps(dict(schema="sim.batch.v1", jobs=jobs)), encoding="utf8")
    return subprocess.run([sys.executable, "-B", "-m", "sim.batch", str(file), "--stdout-only",
                           "--rules", str(STANDARD)], cwd=folder, env=environment(),
                          capture_output=True, encoding="utf8", timeout=120)


def launch(module, folder, *extra):
    return subprocess.run([sys.executable, "-B", "-m", module, "--profiles", str(folder), "--no-browser",
                           *(extra or ("--builtin-only",))], cwd=folder, env=environment(),
                          capture_output=True, encoding="utf8", timeout=60)


@unittest.skipUnless(EXTRA, "Studio requires aiohttp")
class Startup(unittest.TestCase):
    """Every refusal is a real process that ends before it announces an address."""

    def refused(self, cases):
        with TemporaryDirectory() as tmp, ThreadPoolExecutor(2) as pool:
            running = []
            for i, (name, module, prepare, expected) in enumerate(cases):
                folder = Path(tmp) / str(i)
                base = standin.write(folder)
                running.append((name, expected, pool.submit(launch, module, folder, *(prepare(base) or ()))))
            for name, expected, task in running:
                with self.subTest(case=name):
                    p = task.result()
                    self.assertEqual(p.returncode, 2, p.stderr)
                    self.assertIn(expected, p.stderr)
                    self.assertNotIn("http://", p.stdout)

    def test_unmodified_launcher_refuses_missing_and_substituted_profiles(self):
        def remove(name):
            return lambda base: (base / name).unlink()
        self.refused([
            ("complete stand-in", "sim.studio", lambda base: None, "规则指纹不符"),
            ("no rules", "sim.studio", remove("rules.json"), "缺少转换档"),
            ("no openings", "sim.studio", remove("openings.json"), "缺少转换档")])

    def test_each_file_is_checked_when_the_others_are_accepted(self):
        def remove(name):
            return lambda base: (base / name).unlink()

        def alter(name, **change):
            def edit(base):
                data = json.loads((base / name).read_text(encoding="utf8"))
                (base / name).write_text(json.dumps(dict(data, **change)), encoding="utf8")
            return edit

        def scripted(then):
            def edit(base):
                then(base)
                (base / "ai.json").write_text("{}")
                return "--ai-config", str(base / "ai.json")
            return edit

        def swap(base):
            (base / "systems.json").write_bytes((base / "openings.json").read_bytes())

        def civilizations(base):
            (base / "civilizations.json").write_text('{"labels": []}')

        def truncated(base):
            (base / "systems.json").write_text('{"timing"')

        self.refused([(name, MODULE, prepare, expected) for name, prepare, expected in (
            ("rules", alter("rules.json", label="changed"), "规则指纹不符"),
            ("openings", alter("openings.json", changed=1), "match 的配套机制配置指纹不符"),
            ("no systems", remove("systems.json"), "缺少转换档"),
            ("systems", swap, "arena 的配套机制配置指纹不符"),
            ("truncated", truncated, "error:"),
            ("no index", remove("lookup.json"), "缺少转换档的对象索引"),
            ("index", alter("lookup.json", changed=1), "对象索引与联合转换档版本不符"),
            ("no civilizations", remove("civilizations.json"), "缺少转换档的文明脚本编号"),
            ("builtin civilizations", civilizations, "文明脚本编号与联合转换档版本不符"),
            ("civilizations", scripted(civilizations), "文明脚本编号与联合转换档版本不符"))])


@unittest.skipUnless(EXTRA, "Studio requires aiohttp")
class Service(unittest.IsolatedAsyncioTestCase):
    async def test_twelve_saved_replays_equal_batch_in_both_directions(self):
        from aiohttp import ClientSession
        cases = list(pairs())
        self.assertEqual(len(cases), 12)
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            standin.write(d)
            done = await asyncio.to_thread(batch, d, [job for _, job in cases])
            self.assertEqual(done.returncode, 0, done.stderr + done.stdout[-1000:])
            rows = {r["id"]: r for r in json.loads(done.stdout)["rows"]}
            self.assertEqual({r["status"] for r in rows.values()}, {"ok"})
            for name in {i[:-2] for i in rows}:
                self.assertNotEqual(rows[name + "-0"]["state"], rows[name + "-1"]["state"], name)
            async with server(d, d, module=MODULE) as url, ClientSession() as http, asyncio.timeout(150):
                await compare_service(self, http, url, cases, rows,
                                      rules=standin.RULES.fingerprint, mechanics=MECHANICS)

    async def test_script_civilization_through_the_real_control_channel(self):
        from aiohttp import ClientSession
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            standin.write(d)
            (d / "p.per").write_text("(defrule (true) => (set-goal 1 1))\n"
                                     "#load-if-defined DIFFICULTY-EASY\n(defrule (true) => (set-goal 2 1))\n#end-if\n")
            (d / "ai.json").write_text(json.dumps({"p": dict(root=".", entry="p.per", label="公开短脚本",
                                                             civ="cavalry")}))
            async with (server(d, d, module=MODULE, scripts=("--ai-config", str(d / "ai.json"))) as url,
                        ClientSession() as http, asyncio.timeout(60)):
                async with http.get(url + "/api/catalog") as r:
                    script, = (await r.json())["match"]["scripts"]
                # The lobby offers and preselects from this list, so the choice is visible there.
                self.assertEqual(script["playable"], ["cavalry"])
                async with http.ws_connect(url + "/control", origin=url) as ws:
                    await ws.receive_json()
                    for i, civ in enumerate(("", "agrarian", "cavalry"), 1):
                        form = dict(mode="match", limit_s=4, seats=[
                            dict(ai="p", civ=civ, difficulty="standard"), {}])
                        async with http.post(url + "/api/preview", json=form, headers={"Origin": url}) as r:
                            preview = r.status, await r.json()
                        await ws.send_json(dict(id=i, op="load", config=form))
                        state = await ws.receive_json()
                        with self.subTest(civ=civ):
                            if civ != "cavalry":
                                self.assertEqual((preview[0], state["type"]), (400, "error"))
                                for message in (preview[1]["message"], state["message"]):
                                    self.assertIn("指定文明 cavalry", message)
                                continue
                            self.assertEqual((preview[0], preview[1]["civs"]), (200, ["cavalry", ""]))
                            meta = state["meta"]
                            self.assertEqual(meta["scripts"]["1"]["civ"], "cavalry")
                            self.assertEqual(meta["scripts"]["1"]["rules"], 2)
                            self.assertEqual(meta["config"]["seats"][0]["civ"], "cavalry")
                    for i in range(4, 4 + meta["limit"]):
                        await ws.send_json(dict(id=i, op="tick"))
                        state = await ws.receive_json()
                        self.assertFalse(state["status"]["error"])
                    async with http.get(url + "/api/replays/" + state["saved"]) as r:
                        replay = await r.json()
                    self.assertEqual(replay["meta"]["scripts"]["1"]["civ"], "cavalry")
                    self.assertEqual(replay["summary"]["result"]["players"]["1"]["civ"], "cavalry")
                    self.assertNotIn("civ", replay["summary"]["result"]["players"]["2"])


if __name__ == "__main__":
    unittest.main()
