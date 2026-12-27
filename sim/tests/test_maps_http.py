"""Local-only HTTP map library contract. No DAT, workshop assets or real AI required."""
from __future__ import annotations

import base64
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sim import converted
from sim.tests import studio_standin
from sim.tests.test_maps import SAMPLE, DEPENDENCY


@unittest.skipUnless(importlib.util.find_spec("aiohttp"), "needs the studio extra")
class MapTransport(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import ClientSession
        from aiohttp.test_utils import TestServer
        from sim.studio.server import application
        self.enterContext(studio_standin.pinned())
        folder = Path(self.enterContext(TemporaryDirectory()))
        studio_standin.write(folder)
        profiles = {name: converted.load(name, folder) for name in ("arena", "match")}
        rules, opts = profiles["match"].rules, profiles["match"].options
        self.worker = opts["worker"]
        catalog = SimpleNamespace(objects={109: opts["base"], 83: opts["worker"], 448: "scout"},
                                  rules=rules, civilizations={})
        self.enterContext(patch.object(converted, "script_catalog", return_value=(catalog, ())))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        host = await self.enterAsyncContext(TestServer(application(profiles, self.root)))
        self.url = str(host.make_url("/")).rstrip("/")
        self.client = await self.enterAsyncContext(ClientSession())
        self.headers = {"Origin": self.url}

    async def upload(self, name, data, expected=400, **params):
        async with self.client.post(self.url+"/api/maps/import", headers=self.headers,
                                    params=dict(name=name, **params), data=data) as response:
            body = await response.json()
            self.assertEqual(response.status, expected, str(body)[:200])
            return body

    async def test_fixed_positions_belong_to_the_layout_not_the_alliance(self):
        code = (b"<LAND_GENERATION> create_player_lands { terrain_type DIRT number_of_tiles 40 } "
                b"<OBJECTS_GENERATION> create_object TOWN_CENTER { set_place_for_every_player }")
        opts = dict(players=4, size=120, teams="1,2,1,2", seed=1000)
        default = await self.upload("four.rms", code, 200, **opts)
        fixed = await self.upload("four.rms", code, 200, **opts, teamPositions=1)
        shuffled = await self.upload("four.rms", code, 200, **opts, teamPositions=0)
        self.assertEqual(default, fixed)
        self.assertIs(fixed["source"]["teamPositions"], True)
        self.assertIs(shuffled["source"]["teamPositions"], False)
        self.assertNotEqual(shuffled["id"], fixed["id"])
        self.assertEqual(shuffled["slots"], fixed["slots"])
        self.assertEqual([r["team"] for r in fixed["slots"]], [1, 2, 1, 2])
        for doc in (fixed, shuffled):
            self.assertFalse(doc["blocked"])
            self.assertFalse(doc["trainingEligible"])
        await self.upload("four.rms", code, **opts, teamPositions="unknown")
        await self.upload("four.aoe2scenario", code, teamPositions="0")
        duplicate = [("name", "four.rms"), ("teamPositions", "0"), ("teamPositions", "1")]
        async with self.client.post(self.url+"/api/maps/import", headers=self.headers, params=duplicate,
                                    data=code) as response:
            self.assertEqual(response.status, 400)

    async def test_registration_option_is_explicit_and_only_for_random_maps(self):
        code = (b"<LAND_GENERATION> create_player_lands { terrain_type DIRT number_of_tiles 40 } "
                b"<OBJECTS_GENERATION> create_object TOWN_CENTER { set_place_for_every_player }")
        plain = await self.upload("start.rms", code, 200)
        grouped = await self.upload("start.rms", code, 200, editorOrder="1")
        self.assertNotIn("registrationOrder", plain["source"])
        self.assertEqual(grouped["source"]["registrationOrder"], "editor.v1")
        self.assertNotEqual(grouped["id"], plain["id"])
        self.assertEqual(grouped["slots"], plain["slots"])
        self.assertFalse(grouped["trainingEligible"])
        self.assertEqual(plain, await self.upload("start.rms", code, 200))
        for arg in ("0", "true", "", "2"):
            await self.upload("start.rms", code, editorOrder=arg)
        for ext in (".aoe2record", ".aoe2scenario"):
            await self.upload("start"+ext, code, editorOrder="1")
        duplicate = [("name", "test.rms"), ("editorOrder", "1"), ("editorOrder", "1")]
        async with self.client.post(self.url+"/api/maps/import", headers=self.headers, params=duplicate,
                                    data=code) as response:
            self.assertEqual(response.status, 400)

    async def test_origin_types_and_dependency_fails_closed(self):
        async with self.client.post(self.url+"/api/maps/import?name=selected.rms", data=SAMPLE) as r:
            self.assertEqual(r.status, 403)
        async with self.client.get(self.url+"/api/maps", headers={"Origin": "https://example.org"}) as r:
            self.assertEqual(r.status, 403)
        for name in ("../parent.rms", "test.xs", "other:part.rms", "unknown.zip"):
            await self.upload(name, b"ignored")
        await self.upload("test.rms", b"not a number", players="many")
        await self.upload("test.rms", SAMPLE, players=2, teams="1,1")
        await self.upload("test.rms", b'{"test.rms": "%"}', bundle=1)
        await self.upload("test.rms", b'{"test.rms": "AQ==", "../bad": "AA=="}', bundle=1)
        await self.upload("test.rms", SAMPLE, path="unused")
        await self.upload("test.aoe2record", b"invalid", seed=1)
        await self.upload("test.aoe2scenario", b"")
        self.assertFalse(list(self.root.rglob("*.json")))
        body = await self.upload("test.rms", SAMPLE, 200)
        self.assertTrue(body["blocked"])
        async with self.client.get(self.url+"/api/maps/"+body["id"]) as r:
            self.assertIsNone((await r.json())["preview"])
        async with self.client.get(self.url+"/api/maps/"+body["id"]+"/access") as r:
            self.assertEqual(r.status, 400)
            self.assertIn("阻塞", (await r.json())["message"])

    async def test_editor_terrain_flag_is_explicit_and_scoped(self):
        for name, mode in (("test.rms", "1"), ("test.aoe2record", "1"),
                           ("test.aoe2scenario", "0"), ("test.aoe2scenario", "true")):
            answer = await self.upload(name, b"x", baseTerrain=mode)
            self.assertRegex(answer["message"], "选项|参数")
        with patch("sim.maps.library.Library.add", return_value=dict(blocked=True)) as add:
            await self.upload("a.aoe2scenario", b"a", 200, baseTerrain="1")
            add.assert_called_once_with("a.aoe2scenario", b"a", base_terrain=True)
            await self.upload("b.aoe2scenario", b"b", 200)
            add.assert_called_with("b.aoe2scenario", b"b")

    async def test_quantity_pair_only_accepts_one_content_key_on_editor_inputs(self):
        key = "d"*64
        for name, value in (("test.rms", key), ("test.aoe2record", key), ("test.aoe2scenario", "../local"),
                            ("test.aoe2scenario", "")):
            answer = await self.upload(name, b"x", amountsFrom=value)
            self.assertRegex(answer["message"], "参数|储量")
        with patch("sim.maps.library.Library.add", return_value=dict(blocked=False)) as add:
            async with self.client.post(self.url+"/api/maps/import", headers=self.headers, data=b"x",
                    params=[("name", "map.aoe2scenario"), ("amountsFrom", key), ("amountsFrom", key)]) as r:
                self.assertEqual(r.status, 400)
            add.assert_not_called()
            await self.upload("map.aoe2scenario", b"scene", 200, amountsFrom=key, baseTerrain="1")
            add.assert_called_once_with("map.aoe2scenario", b"scene", amounts_from=key, base_terrain=True)

    async def test_explicit_bundle_and_real_preview_path(self):
        files = {"groves.rms": SAMPLE, **DEPENDENCY}
        bundle = json.dumps({k: base64.b64encode(v).decode("ascii") for k, v in files.items()})
        result = await self.upload("groves.rms", bundle, 200, bundle=1, seed="-1234", size=80, players=2, teams="1,2")
        self.assertEqual([p["team"] for p in result["slots"]], [1, 2])
        self.assertFalse(result["blocked"], str(result["issues"])[:300])
        self.assertFalse(result["trainingEligible"])
        self.assertEqual(result["source"]["seed"], -1234)
        async with self.client.get(self.url+"/api/maps") as r:
            listing = await r.json()
            self.assertEqual([result], listing["maps"])
            self.assertNotIn(str(self.root), str(listing))
        async with self.client.get(self.url+"/api/maps/"+result["id"]) as r:
            detail = await r.json()
            doc = detail["preview"]
        self.assertEqual(detail["workersBySeat"], result["workersBySeat"])
        self.assertEqual(set(result["workersBySeat"]), {"1", "2"})
        for seat, count in result["workersBySeat"].items():
            self.assertEqual(count, sum(owner == int(seat) and kind == self.worker
                                        for owner, kind, _ in doc["units"]))
        self.assertNotIn("workersBySeat", doc)
        endpoint = self.url+"/api/maps/"+result["id"]+"/access"
        async with self.client.get(endpoint, headers={"Origin": "https://example.org"}) as r:
            self.assertEqual(r.status, 403)
        async with self.client.get(endpoint) as r:
            self.assertEqual(r.status, 200)
            stats = await r.json()
            self.assertEqual(stats["id"], result["id"])
            self.assertFalse(stats["trainingEligible"])
            self.assertEqual(set(stats["seats"]), {"1", "2"})
            self.assertNotIn("preview", stats)
            self.assertNotIn("landLinks", result)
            self.assertNotIn("clearingExamples", doc)
            self.assertEqual([(k["origin"], k["target"]) for k in stats["landLinks"]], [(1, 2), (2, 1)])
            self.assertIsInstance(stats["clearingExamples"], dict)
            for row in stats["seats"].values():
                self.assertGreater(row["workers"], 0)
                self.assertIn("forest", row["supplyWithin15"])
        cfg = dict(mode="match", seats=[{"team": 1}, {"team": 2}], mapReview=False, mapKey=result["id"])
        async with self.client.post(self.url+"/api/preview", json=cfg, headers=self.headers) as r:
            candidate = await r.json()
            self.assertEqual(r.status, 200, str(candidate)[:300])
            for key in ("rows", "terrainIds", "heights", "sites", "animals", "relics", "units"):
                self.assertEqual(candidate[key], doc[key], key)
            self.assertEqual(sorted(doc["forest"]), sorted(candidate["forest"]))
        for change in (dict(stock=[0]*4), dict(wildlife=True), dict(terrain="islands"),
                       dict(mapKey="0"*64), dict(seats=[{}, {}, {}]), dict(seats=[{}, {}]), dict(mapReview=1)):
            async with self.client.post(self.url+"/api/preview", json={**cfg, **change}, headers=self.headers) as r:
                self.assertEqual(r.status, 400, str(change))
