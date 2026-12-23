"""Compare the actual Studio and batch commands, not two instances of the UI builder."""
import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from sim import armies, converted, match
from sim.rules import Rules
from sim.studio.battle import Battle
from sim.studio.scenes import Scenario

ROOT = Path(__file__).resolve().parents[2]
STANDARD = ROOT / "sim" / "standard.json"
EXTRA = importlib.util.find_spec("aiohttp") is not None
PROFILE_DIR = os.environ.get("AOE2_TEST_PROFILES")


def scenario_pairs():
    """Independent form and headless inputs. Studio free deployment uses armies."""
    seats = [dict(team=i) for i in (1, 1, 2)]
    teams = [1, 1, 2]
    units = [dict(owner=i, kind=k, pos=p) for i, k, p in
             [(1, "archer", [5, 8]), (2, "spearman", [7, 11]), (3, "skirmisher", [19, 9])]]
    rows = ["." * 30] * 18
    for reverse in (False, True):
        common = dict(seed=37, reverse=reverse)
        match = dict(teams=teams, strategies=["balanced"]*3, ages=[1]*3, civs=[""]*3,
                     spacing=36, terrain="open", cap=100, hz=2, interval=3, limit_s=6)
        yield (dict(**common, mode="match", seats=[dict(s, strategy="balanced") for s in seats], limit_s=6),
               dict(**common, id=f"match-{int(reverse)}", mode="match", config=match))
        armies = dict(map=dict(terrain="custom", rows=rows), hz=4, interval=1,
                      limit_s=6, victory="last_standing",
                      seats=[dict(id=u["owner"], team=s["team"], age=4, civ="", techs=[],
                                  tactic="charge", units=[dict(kind=u["kind"], pos=u["pos"])])
                             for s, u in zip(seats, units)])
        yield (dict(**common, mode="arena", seats=seats, rows=rows, units=units, limit_s=6),
               dict(**common, id=f"arena-{int(reverse)}", mode="armies", config=armies))


def environment(profiles=None):
    # Test artifacts and the user's .env are never mixed; modules come from this checkout.
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    env.pop(converted.KEY, None)
    if profiles is not None:
        env[converted.KEY] = str(Path(profiles).resolve())
    return env


def cli_batch(folder, *, profiles=None, extra=()):
    settings = folder / "jobs.json"
    settings.write_text(json.dumps(dict(schema="sim.batch.v1", jobs=[j for _, j in scenario_pairs()])),
                        encoding="utf8")
    return subprocess.run([sys.executable, "-B", "-m", "sim.batch", str(settings), "--stdout-only", *extra],
                          cwd=folder, env=environment(profiles), capture_output=True,
                          encoding="utf8", timeout=120)


def server_origin(line):
    """Accept only the launcher's loopback URL; the WS Origin has no trailing slash."""
    m = re.fullmatch(rb"AOE2 Sim Studio[ \t]+(http://127\.0\.0\.1:([1-9][0-9]{0,4}))/?(?:\r?\n)?", line)
    if not m or int(m[2]) > 65535:
        raise AssertionError("Studio did not announce a loopback address: " + repr(line))
    return m[1].decode("ascii")


class Portable(unittest.TestCase):
    def test_launcher_banner_to_exact_websocket_origin(self):
        header = b"AOE2 Sim Studio   "
        origin = b"http://127.0.0.1:43123"
        # Actual __main__.serve announcement includes '/' and print's newline.
        for tail in (b"/\n", b"/\r\n", b"\r\n"):
            self.assertEqual(server_origin(header + origin + tail), origin.decode("ascii"))
        for invalid in (origin + b"/control", origin + b"//", origin + b"?x=1",
                        b"http://127.0.0.1.evil:43123/", b"http://127.0.0.1:65536/",
                        b"http://127.0.0.1:0/", origin + b"/\nignored"):
            with self.subTest(invalid=invalid), self.assertRaises(AssertionError):
                server_origin(header + invalid)

    def test_public_batch_extended_profile_path_matches_both_modes_and_mirrors(self):
        with TemporaryDirectory() as folder:
            p = cli_batch(Path(folder), extra=("--rules", str(STANDARD), "--verify"))
        self.assertEqual(p.returncode, 0, p.stdout[-1500:] + p.stderr)
        report = json.loads(p.stdout)
        self.assertTrue(report["comparison"]["all_match"])
        self.assertEqual(report["summary"]["counts"], {"ok": 4})
        rules = Rules.load(STANDARD)
        fp = rules.fingerprint
        states = {}
        for row in report["rows"]:
            result = row["result"]
            self.assertEqual(result["fingerprint"], fp)
            self.assertEqual([result["players"][str(i)]["team"] for i in (1, 2, 3)], [1, 1, 2])
            states[row["id"]] = row["state"]
        for mode in ("match", "arena"):
            self.assertNotEqual(states[mode+"-0"], states[mode+"-1"])
        # Also exercise the public fixed-tick driver as a component. This
        # does not run the Studio loader, start a server or advertise a DAT.
        for form, job in scenario_pairs():
            with self.subTest(case=job["id"]):
                config = job["config"]
                args = dict(seed=job["seed"], rules=rules, reverse=job["reverse"])
                world, policies = (match.setup(match.Match(**config), **args)
                                   if job["mode"] == "match" else armies.setup(config, **args))
                periods = {k: world.ticks(config["interval"]) for k in world.players}
                scenario = Scenario(form, form["mode"], form["seats"], job["seed"], job["reverse"],
                                    world, policies, periods, {}, config)
                driver = Battle(scenario)
                driver.advance(world.limit)
                self.assertFalse(driver.error)
                self.assertTrue(driver.closed)
                self.assertEqual(driver.summary()["checksum"], states[job["id"]])

    def test_batch_retains_strict_schema_and_reference_only_inheritance(self):
        from sim.batch import run_batch
        _, job = next(scenario_pairs())
        for fields in ({"extends": "another-profile.json"}, {"unrecognized-field": 1}):
            invalid = dict(schema="sim.rules.v1", label="invalid", **fields)
            row, = run_batch([job], rules=invalid)["rows"]
            self.assertEqual(row["status"], "unsupported")
            self.assertNotIn("state", row)

    @unittest.skipUnless(EXTRA, "Studio requires aiohttp")
    def test_actual_studio_command_stops_before_listening(self):
        with TemporaryDirectory() as folder:
            d = Path(folder)
            def launch():
                return subprocess.run([sys.executable, "-B", "-m", "sim.studio", "--builtin-only",
                                       "--profiles", str(d), "--no-browser"],
                                      cwd=d, env=environment(), capture_output=True, encoding="utf8", timeout=12)
            missing = launch()
            self.assertEqual(missing.returncode, 2)
            self.assertIn("缺少转换档", missing.stderr)
            self.assertNotIn("http://", missing.stdout)
            base = d / "live-v1"
            base.mkdir()
            (base / "rules.json").write_bytes(STANDARD.read_bytes())
            (base / "openings.json").write_bytes((ROOT / "sim" / "openings.json").read_bytes())
            wrong = launch()
            self.assertEqual(wrong.returncode, 2)
            self.assertIn("规则指纹不符", wrong.stderr)
            self.assertNotIn("http://", wrong.stdout)


@asynccontextmanager
async def server(folder, profiles):
    # Use the same module Studio.cmd launches. An ephemeral loopback port and
    # --builtin-only keep unrelated sessions and private AI packages out of the test.
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-B", "-m", "sim.studio", "--builtin-only", "--no-browser",
        "--profiles", str(profiles), "--data-dir", str(folder), cwd=folder,
        env=environment(profiles), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        line = await asyncio.wait_for(process.stdout.readline(), timeout=30)
        yield server_origin(line)
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()


@unittest.skipUnless(PROFILE_DIR and EXTRA, "positive parity requires verified live-v1 parent and aiohttp")
class Joint(unittest.IsolatedAsyncioTestCase):
    async def test_real_service_batch_and_saved_replays(self):
        from aiohttp import ClientSession
        profiles = Path(PROFILE_DIR).resolve()
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            batch = await asyncio.to_thread(cli_batch, d, profiles=profiles)
            self.assertEqual(batch.returncode, 0, batch.stderr + batch.stdout[-1000:])
            rows = {r["id"]: r for r in json.loads(batch.stdout)["rows"]}
            self.assertEqual(len(rows), 4)
            async with server(d, profiles) as url, ClientSession() as http, asyncio.timeout(120):
                async with http.get(url + "/") as r:
                    r.raise_for_status()
                    self.assertIn("studio.js", await r.text())
                async with http.get(url + "/api/catalog") as r:
                    r.raise_for_status()
                    catalog = await r.json()
                for mode, expected in (("match", converted.BOOK), ("arena", converted.WEAPONS)):
                    self.assertEqual((catalog[mode]["rules"], catalog[mode]["mechanics"]),
                                     (converted.LIVE, expected))
                async with http.ws_connect(url + "/control", origin=url) as ws:
                    self.assertEqual((await ws.receive_json())["type"], "ready")
                    seq = 0

                    async def send(op, **extra):
                        nonlocal seq
                        seq += 1
                        await ws.send_json(dict(id=seq, op=op, **extra))
                        state = await ws.receive_json()
                        self.assertEqual(state.get("ack"), seq, state.get("message"))
                        self.assertNotEqual(state["type"], "error", state.get("message"))
                        return state

                    for cfg, job in scenario_pairs():
                        with self.subTest(case=job["id"]):
                            state = await send("load", config=cfg)
                            expected = rows[job["id"]]
                            self.assertEqual(state["meta"]["rules"], expected["result"]["fingerprint"])
                            self.assertEqual(state["meta"]["mechanics"], catalog[cfg["mode"]]["mechanics"])
                            self.assertEqual(state["meta"]["config"]["reverse"], cfg["reverse"])
                            self.assertEqual([s["team"] for s in state["frame"]["stats"]], [1, 1, 2])
                            state_initial = state["meta"]["initial"]
                            self.assertIsNone(state["seat"])
                            opening_frame = state["frame"]
                            limit = state["meta"]["limit"]
                            for _ in range(limit):
                                state = await send("tick")
                                self.assertFalse(state["status"]["error"])
                                if state["status"]["result"]:
                                    break
                            self.assertTrue(state["status"]["result"])
                            self.assertTrue(state["saved"])
                            async with http.get(url + "/api/replays/" + state["saved"]) as r:
                                r.raise_for_status()
                                replay = await r.json()
                            self.assertEqual(replay["meta"]["initial"], state_initial)
                            self.assertTrue(state_initial)
                            # Compare equally scoped referee frames, not only their ticks.
                            self.assertIsNone(state["seat"])
                            self.assertEqual(replay["frames"][0], opening_frame)
                            self.assertEqual(replay["frames"][-1], state["frame"])
                            self.assertEqual(replay["frames"][0]["tick"], 0)
                            self.assertEqual(replay["frames"][-1]["tick"], expected["result"]["tick"])
                            self.assertEqual(replay["summary"]["checksum"], expected["state"])
                            for key in ("status", "winners", "players"):
                                self.assertEqual(replay["summary"]["result"][key], expected["result"][key])
