"""Offline tests for the frames-only experiment. No profiles or saved games."""
from __future__ import annotations

import gzip
import json
import struct
import subprocess
import sys
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from sim.studio.archive import encoded
from tools import frame_study as fs


def changes():
    # The same local handle can occur for different owners. Neither kind nor
    # handle alone identifies a row. Some arrays have no handles at all.
    a = {"owner": "1", "id": "u1", "kind": "archer", "pos": [0.0, -0.0], "hp": 10, "target": None}
    b = {"owner": "1", "id": "u2", "kind": "archer", "pos": [1, 1], "hp": 10, "target": "c1"}
    c = {"owner": "2", "id": "u1", "kind": "archer", "pos": [2, 2], "hp": 10}
    born = {"owner": "1", "id": "u3", "kind": "scout", "pos": [3, 3], "hp": 20}
    upgraded = dict(b, kind="crossbowman", hp=9.999999999999998)
    moved = dict(a, pos=[999.1234567890123, 5e-324])
    del moved["target"]
    rows = [[a, b, c], [moved, b], [born, upgraded, moved], [c, born, upgraded],
            [upgraded, c, born], [upgraded, dict(c, hp=0)], [upgraded], [], [a]]
    frames = []
    for i, units in enumerate(rows):
        frame = {"tick": 40 + i, "units": units, "nodes": [], "defs": {},
                 "stats": [{"owner": "1"}, {"owner": "2"}]}
        frame["extra"] = [True, 1, 1.0, 0.0, -0.0, False, None, {"中文": [None, {}]}, []][i]
        if i == 4:
            frame["units"][0] = dict(reversed(upgraded.items()))
            frame["stats"].reverse()
            frame = dict(reversed(frame.items()))
        if i == 6:
            frame["fallen"] = [{"id": "u1", "owner": "2"}]
        frames.append(frame)
    return frames


def baseline_size(frames):
    """Stream the compact array using the Studio writer's JSON and gzip settings."""
    buffer = BytesIO()
    with gzip.GzipFile(filename="", fileobj=buffer, mode="wb", compresslevel=2) as zipped:
        zipped.write(b"[")
        for i, frame in enumerate(frames):
            if i:
                zipped.write(b",")
            zipped.write(encoded(frame))
        zipped.write(b"]")
    return len(buffer.getvalue())


class CodecTests(unittest.TestCase):
    def test_sequential_and_shuffled_reads_are_byte_exact(self):
        frames = changes()
        originals = list(map(encoded, frames))
        for interval in (1, 2, 4, 9, 20):
            with self.subTest(interval=interval):
                data = fs.pack(frames, interval)
                self.assertEqual(list(map(encoded, fs.decode(data))), originals)
                for i in (8, 0, 4, 3, 7, 6, 2, 1, 5, 4):
                    self.assertEqual(encoded(fs.read_frame(data, i)), originals[i])
                for i in (-1, len(frames)):
                    with self.assertRaises(IndexError):
                        fs.read_frame(data, i)
        self.assertEqual(list(map(encoded, frames)), originals)

    def test_only_changed_properties_and_no_dependency_on_other_blocks(self):
        frames = [{"tick": i, "units": [{"name": "unchanged", "hp": 20 - i}]} for i in range(5)]
        data = bytearray(fs.pack(frames, 2))
        count, interval, first, second, third, end = struct.unpack_from("<6Q", data)
        self.assertEqual((count, interval, first, end), (5, 2, 48, len(data)))
        key, patch = json.loads(gzip.decompress(data[first:second]))
        self.assertEqual(key, frames[0])
        self.assertNotIn("unchanged", json.dumps(patch))
        self.assertEqual(json.loads(gzip.decompress(data[third:]))[0], frames[4])
        data[first] ^= 1
        self.assertEqual(fs.read_frame(data, 3), frames[3])
        with self.assertRaises(gzip.BadGzipFile):
            fs.verify(data, list(map(encoded, frames)))
        with self.assertRaises(ValueError):
            fs.verify(fs.pack(frames, 2)[:-1], list(map(encoded, frames)))

    def test_valid_gzip_with_lost_or_coerced_fields_fails_verification(self):
        originals = list(map(encoded, changes()))
        for old_index, replacement in ((0, 1), (1, 1.0), (3, -0.0), (7, {"中文": [None]})):
            frames = changes()
            frames[old_index]["extra"] = replacement
            with self.assertRaisesRegex(ValueError, "mismatch"):
                fs.verify(fs.pack(frames, 4), originals)
        frames = changes()
        del frames[0]["units"][0]["target"]
        with self.assertRaisesRegex(ValueError, "mismatch"):
            fs.verify(fs.pack(frames, 2), originals)
        frames = changes()
        frames[-1] = dict(reversed(frames[-1].items()))
        with self.assertRaisesRegex(ValueError, "mismatch"):
            fs.verify(fs.pack(frames, 3), originals)

    def test_input_must_be_a_contiguous_window_for_one_view(self):
        for rows in ([], [""], ["{}"], ["[]"], ['{"tick":true}'], ['{"tick":-1}'],
                     ['{"tick":0.0}'], ['{"tick":0,"a":{"x":1,"x":2}}'],
                     ['{"tick":0,"x":NaN}'], ['{"tick":0,"x":1e500}'],
                     ['{"tick":0}', '{"tick":2}'], ['{"tick":5}', '{"tick":5}'],
                     ['{"tick":3}', '{"tick":2}'],
                     ['{"tick":0,"stats":[{"owner":"1"}]}', '{"tick":1,"stats":[{"owner":"2"}]}']):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                fs.study(rows)


class MeasurementTests(unittest.TestCase):
    def test_same_raw_frames_gzip_index_and_sampled_control(self):
        frames = changes()
        result = fs.study([encoded(f).decode() for f in frames], interval=4, reads=100, hz=3)
        self.assertTrue(result["verified"])
        self.assertEqual((result["first_tick"], result["last_tick"], result["reads"]), (40, 48, 9))
        full = baseline_size(frames)
        chunked = len(fs.pack(frames, 4))
        self.assertEqual(result["whole"]["bytes"], full)
        self.assertEqual(result["chunked"]["bytes"], chunked)
        self.assertEqual(result["chunked"]["index_bytes"], 16 + 4 * 8)
        self.assertEqual(result["ratio"], chunked / full)
        self.assertFalse(result["continue_evaluation"])
        sample = [frames[i] for i in (0, 2, 8)]
        self.assertEqual(result["match_sample"],
                         {"stride": 6, "frames": 3, "gzip_bytes": baseline_size(sample)})
        for key in ("whole", "chunked"):
            self.assertGreaterEqual(result[key]["encode_ms"], 0)
            self.assertGreaterEqual(result[key]["seek"]["p95_ms"], result[key]["seek"]["median_ms"])

    def test_compressible_control_and_one_frame_tail(self):
        lines = [json.dumps({"tick": i, "fixed": "z" * 3000}) for i in range(65)]
        result = fs.study(lines, interval=32, reads=3)
        self.assertLess(2 * result["chunked"]["bytes"], result["whole"]["bytes"])
        self.assertTrue(result["continue_evaluation"])
        self.assertNotIn("match_sample", result)
        self.assertFalse(fs.study(lines[:1], interval=1)["continue_evaluation"])

    def test_sample_budget_thins_and_keeps_the_last_frame(self):
        frames = [{"tick": i} for i in range(7202)]
        sample = fs._sample(frames, list(map(encoded, frames)), hz=1)
        kept = frames[::4] + frames[-1:]
        self.assertEqual((sample["stride"], sample["frames"]), (4, len(kept)))
        self.assertEqual(sample["gzip_bytes"], baseline_size(kept))

    def test_public_battle_referee_and_seat_are_separate(self):
        hz, streams = fs.demo()
        self.assertEqual(hz, 10)
        ref, seat = [list(fs.snapshots(lines)) for lines in streams]
        for frames, lines in zip((ref, seat), streams, strict=True):
            self.assertEqual([f["tick"] for f in frames], list(range(161)))
            result = fs.study(lines, interval=32, reads=3, hz=hz)
            self.assertTrue(result["verified"])
            self.assertEqual(result["match_sample"]["frames"], 9)
            self.assertEqual(result["whole"]["bytes"], baseline_size(frames))
        self.assertTrue(any(f["flights"] for f in ref))
        self.assertTrue(all("flights" not in f and len(f["stats"]) == 1 for f in seat))
        with self.assertRaises(ValueError):
            fs.study(streams[0][:2] + streams[1][2:])


class CommandTests(unittest.TestCase):
    def run_tool(self, *args):
        result = subprocess.run([sys.executable, "-E", "-S", "-B", "-m", "tools.frame_study", *args],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                check=False, timeout=30)
        for secret in ("private-marker", "不可输出", "Traceback"):
            self.assertNotIn(secret, (result.stdout + result.stderr).decode())
        return result

    def test_distinct_jsonl_inputs_are_only_identified_by_position(self):
        with TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f"private-marker-{n}.jsonl" for n in (2, 4)]
            for count, path in zip((2, 4), paths, strict=True):
                rows = [encoded({"tick": i, "name": "不可输出"}) for i in range(count)]
                path.write_bytes(b"\n".join(rows))
            result = self.run_tool("--interval", "2", "--reads", "2", *paths)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            rows = json.loads(result.stdout)["streams"]
            self.assertEqual([r["frames"] for r in rows], [2, 4])
            self.assertTrue(all(r["verified"] and r["interval"] == 2 for r in rows))
            self.assertNotIn("不可输出", json.dumps(rows, ensure_ascii=False))

    def test_failures_never_echo_arguments_paths_or_input(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "private-marker.jsonl"
            for args in ((path,), ("--interval", "0", path), ("--hz", "-1", path), ("--reads", "0", path),
                         ("--demo", path), ("--private-marker",), ("--interval", "private-marker", path)):
                result = self.run_tool(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")
                self.assertIn("error", json.loads(result.stderr))
            for body in (b"\xff", b'{"tick":1}\n{"tick":3}', b'{"tick":1,"private-marker":'):
                path.write_bytes(body)
                result = self.run_tool(path)
                self.assertEqual((result.returncode, result.stdout), (1, b""))
                self.assertEqual(json.loads(result.stderr)["stream"], 1)


if __name__ == "__main__":
    unittest.main()
