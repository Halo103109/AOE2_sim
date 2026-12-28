"""Synthetic VER 8.9 only. See docs/genie-crosscheck.md for the opt-in parser pair."""

import os
from struct import pack, pack_into
import subprocess
from types import SimpleNamespace
import unittest
import zlib

from tools.genie_crosscheck import compare

PROBE = os.environ.get("GENIE_PROBE")
VERSION = b"VER 8.9\0"
EMPTY_NAME = pack("<HH", 0x0A60, 0)
# Zero optional section counts, 200 blank terrains, no random maps.
TERRAIN = bytes(8) + EMPTY_NAME * 2 + bytes(28) + EMPTY_NAME + bytes(364)
PREFIX = VERSION + bytes(10 + 140) + TERRAIN * 200 + bytes(63 + 8)
END = bytes(28 + 9)  # history and empty 8.9 tree


def _unit(slot, *, ram, flag):
    header = bytearray(136)
    pack_into("<Bh", header, 0, 70 if ram else 15, slot)
    pack_into("<h", header, 11, 77)  # class
    pack_into("<h", header, 22, 73)  # HP
    pack_into("<h", header, 45, 3)   # dead unit
    pack_into("<hf", header, 79, 80, 1.25)  # capacity, decay
    storage = pack("<hfB", 5, 12.25, flag) + pack("<hfB", -1, 0, 0) * 2
    base = header + storage + bytes(23) + EMPTY_NAME + pack("<hh", slot, 9)
    if not ram:
        return base
    movement = pack("<f", 1.5) + bytes(41 + 28)
    combat = pack("<9h", -9, 2, 4, -7, 4, 19, 1, 12, -2) + bytes(80)
    costs = pack("<hhh", 2, 15, 1) + pack("<hhh", -1, 0, 0) * 2
    locations = pack("<h", 2) + pack("<hhBi", 42, 51, 5, 821) + pack("<hhBi", 21, 75, 7, 43)
    return base + movement + combat + costs + locations + bytes(97)


def _civ(slots, *, ram, flag=1):
    pointers = bytearray(1259 * 4)
    for slot in slots:
        pointers[slot * 4] = 1
    head = bytes(1) + EMPTY_NAME + pack("<hhhBh", 0, -1, 0, 0, 1259)
    return head + pointers + b"".join(_unit(slot, ram=ram, flag=flag) for slot in slots)


def sample(flag=1):
    # Tech 0 points to effect 1. Only the second command touches a ram.
    effects = pack("<i", 2) + EMPTY_NAME + bytes(2) + EMPTY_NAME + pack("<h", 2)
    effects += pack("<Bhhhf", 3, 8, 9, -1, 0) + pack("<Bhhhf", 3, 1258, 35, -1, 2.5)
    headers = pack("<i", 1259) + bytes(1259)
    civs = pack("<h", 2) + _civ([6], ram=False, flag=flag) + _civ([35, 422, 548, 1258], ram=True)
    tech = pack("<h", 1) + pack("<h", -1) * 6 + pack("<hhB", 2, 37, 1) + bytes(10)
    tech += bytes(14) + pack("<h", 1) + bytes(12) + EMPTY_NAME + pack("<BhhhBi", 0, 1, 34, 23, 8, 92)
    return PREFIX + effects + headers + civs + tech + END


class GuardTests(unittest.TestCase):
    def test_both_versions_must_match_before_invocation(self):
        for raw, version in [(b"VER 9.0\0", "VER 8.9"), (VERSION, "VER 8.8"), (VERSION[:-1], "VER 8.9")]:
            with self.subTest(raw=raw, version=version), self.assertRaisesRegex(ValueError, "pinned"):
                compare(None, raw, SimpleNamespace(version=version), civ=1, resource=6)

    def test_no_negative_index_or_default_unit(self):
        player = SimpleNamespace(units=[None] * 1259, tech_tree_id=0, team_bonus_id=0)
        dat = SimpleNamespace(version="VER 8.9", civs=[player], unit_headers=[], effects=[], techs=[])
        with self.assertRaisesRegex(ValueError, "negative"):
            compare(None, VERSION, dat, civ=-1, resource=6)
        for unit in (None, SimpleNamespace(id=35)):
            player.units[1258] = unit
            with self.assertRaisesRegex(ValueError, "missing or mismatched"):
                compare(None, VERSION, dat, civ=0, resource=6)


@unittest.skipUnless(PROBE, "needs isolated Tapsa build and genieutils-py source")
class ParserPairTests(unittest.TestCase):
    def parse(self, raw):
        from genieutils.common import ByteHandler
        from genieutils.datfile import DatFile

        reader = ByteHandler(memoryview(raw))
        dat = DatFile.from_bytes(reader)
        self.assertEqual(reader.offset, len(raw))
        return dat

    def probe(self, raw, resource=6):
        return subprocess.run([PROBE, "1", str(resource)], input=zlib.compress(raw, wbits=-15),
                              capture_output=True, timeout=10)

    def test_unknown_version_empty_tables_and_null_pointer_are_failures(self):
        unknown = self.probe(b"VER 9.0\0")
        self.assertIn(b"Aborting", unknown.stderr)
        empty = PREFIX + bytes(4 + 4 + 2 + 2) + END
        self.assertEqual(self.parse(empty).civs, [])
        for result in (unknown, self.probe(empty), self.probe(sample(), resource=7)):
            self.assertEqual((result.returncode, result.stdout), (2, b""))

    def test_order_signed_values_locations_and_effect_link(self):
        raw = sample()
        matched = compare(PROBE, raw, self.parse(raw), civ=1, resource=6)
        self.assertEqual(len(matched), 54)
        rows = "\n".join(matched) + "\n"
        self.assertIn("attack 35 4 -7\nattack 35 4 19\narmour 35 12 -2\n", rows)
        self.assertIn("train 422 51 42 5 821\ntrain 422 75 21 7 43\n", rows)
        self.assertIn("command 1 1 3 1258 35 -1 2.5\ntech 0 1 0 0\n", rows)
        self.assertIn("research_cost 0 2 37 1\n", rows)
        self.assertIn("research 0 34 23 8 92\n", rows)
        self.assertIn("object 6 15 77 73 3 80 1.25 0 0 0 0 0\nstorage 6 5 12.25 1\n", rows)

    def test_storage_high_bit_is_an_observable_difference(self):
        raw = sample(flag=255)
        with self.assertRaises(ValueError) as error:
            compare(PROBE, raw, self.parse(raw), civ=1, resource=6)
        self.assertIn("-storage 6 5 12.25 -1", str(error.exception))
        self.assertIn("+storage 6 5 12.25 255", str(error.exception))
