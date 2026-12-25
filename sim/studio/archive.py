"""Bounded, self-contained referee replays and their launch settings."""
from __future__ import annotations

from argparse import Namespace
from contextlib import contextmanager
from datetime import datetime, timezone
import gzip
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from uuid import uuid4
import zlib

from ..output import destination
from ..per.host_restart import publish
from ..session.codec import ReplayError
from .branch import Saved, header, pack
from .film import BUDGET, Film

NAME = re.compile(r"[0-9]{8}T[0-9]{12}Z-[a-f0-9]{10}\.json\.gz")
MAX_RAW = 48 * 1024**2
MAX_PACKED = 24 * 1024**2


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class Picture(dict):
    """A recorded frame that keeps its own JSON text, so that a page never needs a second one."""
    __slots__ = ("raw",)


def packed(message):
    """``encoded`` for a message. A recorded picture in it is not serialized again."""
    raw = getattr(message.get("frame"), "raw", None)
    if raw is None:
        return encoded(message)
    return encoded({k: v for k, v in message.items() if k != "frame"})[:-1] + b',"frame":' + raw + b"}"


class Tape:
    """Keep the whole timeline. When full, halve temporal resolution, not world steps.

    ``film`` hears of every tick and is never thinned with the pictures. Its rows say when each deed
    happened between two of them.
    """
    def __init__(self, battle, *, budget=MAX_RAW, rows=BUDGET):
        self.meta = battle.info()
        self.stride = 1 if battle.s.mode == "arena" else 2 * battle.world.hz
        self.budget = budget
        self.frames = []
        self.size = self.packed = 0
        self.latest = None      # (world, tick, Picture), only the last one
        self.film = Film(battle, budget=rows)
        self.capture(battle, True)

    def capture(self, battle, force=False):
        tick = battle.world.tick
        self.film.note(battle)
        if not force and not battle.closed and tick % self.stride:
            return
        picture = Picture(battle.snapshot())
        frame = picture.raw = encoded(picture)
        self.latest = battle.world, tick, picture
        blob = zlib.compress(frame, level=1)
        if self.frames and self.frames[-1][0] == tick:
            _, old, n = self.frames.pop()
            self.size -= n
            self.packed -= len(old)
        self.frames.append((tick, blob, len(frame)))
        self.size += len(frame)
        self.packed += len(blob)
        while (len(self.frames) > 2 and
               (self.size > self.budget or self.packed > MAX_PACKED or len(self.frames) > 3600)):
            self.stride *= 2
            last = self.frames[-1]
            self.frames = [f for f in self.frames[:-1] if f[0] % self.stride == 0] + [last]
            self.size = sum(f[2] for f in self.frames)
            self.packed = sum(len(f[1]) for f in self.frames)

    def picture(self, battle):
        """The referee's picture of this moment. A failed tick has changed counters, so it is read again."""
        if self.latest and not battle.error and self.latest[0] is battle.world and self.latest[1] == battle.world.tick:
            return self.latest[2]
        return battle.snapshot()

    def write(self, battle, stream):
        self.capture(battle, True)
        header = dict(schema="sim.studio.v1", meta=self.meta, summary=battle.summary(),
                      sampleTicks=self.stride, created=datetime.now(timezone.utc).isoformat())
        stream.write(encoded(header)[:-1] + b',"frames":[')
        for i, (_, blob, _) in enumerate(self.frames):
            if i:
                stream.write(b",")
            stream.write(zlib.decompress(blob))
        stream.write(b'],"actions":')
        self.film.write(stream)
        stream.write(b"}")


class _Hashed:
    """Pass writes on and digest exactly what the file receives."""
    def __init__(self, stream):
        self.stream, self.sha = stream, sha256()

    def write(self, data):
        self.sha.update(data)
        return self.stream.write(data)

    def flush(self):
        self.stream.flush()


def _run(raw):
    """Run ID in a packed replay, from its leading ``meta``. None if it has none."""
    with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
        head = stream.read(4 * 1024**2).decode(errors="ignore")
    start = '{"schema":"sim.studio.v1","meta":'
    if not head.startswith(start):
        return None
    meta, _ = json.JSONDecoder().raw_decode(head, len(start))
    return (meta.get("run") or {}).get("id")


class Store:
    def __init__(self, data_dir=None):
        options = Namespace(data_dir=data_dir, output=None, stdout_only=False)
        self.root = destination(options, "studio", ".json.gz").parent.absolute()

    def save(self, tape, battle):
        """Write one replay, complete or not at all, and return its identity."""
        self.root.mkdir(parents=True, exist_ok=True)
        name = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:10]}.json.gz"
        path = self.root / name
        try:
            stream = path.open("xb")
        except FileExistsError:
            raise ValueError("回放名冲突，请再保存一次") from None
        try:
            # Closing writes the last buffer, so a full disk may only show there.
            with stream:
                output = _Hashed(stream)
                with gzip.GzipFile(filename="", fileobj=output, mode="wb", compresslevel=2) as zipped:
                    tape.write(battle, zipped)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return Saved(name, output.sha.hexdigest(), tape.meta["run"]["id"])

    def _points(self, name):
        if not NAME.fullmatch(name):
            raise ValueError("回放编号无效")
        return self.root / (name.removesuffix(".json.gz") + ".points")

    def save_points(self, saved, battle, points):
        """A companion of one saved replay. The replay itself is never opened for writing."""
        publish(self._points(saved.name), pack(battle, points, saved), mode=0o600)

    @staticmethod
    def _bound(path, body):
        """The file on disk must be the recording that these points were saved with."""
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != body["replay"]["sha256"] or _run(raw) != body["run"]:
            raise ReplayError("回放文件与恢复点不配对：内容属于另一场对局、已改动或已损坏。"
                              "只能观看，不能从中分支")

    @contextmanager
    def points(self, name):
        """Yield the open file and its header, checked against the replay as it is now.

        Listing and branching both come through here, so neither can use an unpaired file.
        """
        replay = self._locate(name)
        path = self._points(name)
        if path.is_symlink() or not path.is_file():
            raise ValueError("这份回放没有精确恢复点，只能观看，不能从中分支")
        with path.open("rb") as stream:
            body = header(stream, name)
            self._bound(replay, body)
            yield stream, body

    def listing(self):
        if not self.root.is_dir():
            return []
        names = sorted((p.name for p in self.root.iterdir() if NAME.fullmatch(p.name)
                        and not p.is_symlink() and p.is_file()), reverse=True)
        return names[:100]

    def _locate(self, name):
        if type(name) is not str or not NAME.fullmatch(name):
            raise ValueError("回放编号无效")
        path = self.root / name
        if (path.is_symlink() or not path.is_file() or path.resolve().parent != self.root.resolve()
                or path.stat().st_size > 64 * 1024**2):
            raise ValueError("找不到该回放")
        return path

    def read(self, name):
        path = self._locate(name)
        cap = 64 * 1024**2
        with gzip.open(path, "rb") as stream:
            body = stream.read(cap + 1)
        if len(body) > cap or not body.startswith(b'{"schema":"sim.studio.v1",'):
            raise ValueError("回放格式或长度无效")
        return body
