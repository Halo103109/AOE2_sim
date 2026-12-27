"""Content-addressed, local diagnostic openings. The server accepts bytes and keys only."""
from __future__ import annotations

from collections import Counter, OrderedDict
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
from threading import RLock

from ..output import base_directory
from .binary import MAX_BINARY, PACKAGES, read_binary
from .projection import SCHEMA, PROJECTION, canonical, key, offshore_stock, project, whale_markers
from .setup import create, opening_error, tag_map

EXTENSIONS = (*PACKAGES, ".rms")
MAX_DOC = 48 * 1024**2
MAX_CARDS = 128
MAX_CARD = 64 * 1024
IDENTITY = re.compile(r"[0-9a-f]{64}")


def filename(name):
    if (not isinstance(name, str) or not 1 <= len(name) <= 240 or name.strip() != name
            or any(c in name for c in "/\\:") or any(ord(c) < 32 for c in name)
            or Path(name).suffix.lower() not in EXTENSIONS):
        raise ValueError("请选择 .aoe2scenario、.aoe2record 或 .rms 文件")
    return name


def scan(root):
    """Only a CLI caller can name a directory. Never descend through linked directories."""
    folder = Path(root)
    if _link(folder) or not folder.is_dir():
        raise ValueError("没有找到地图库目录")
    for base, folders, files in os.walk(folder):
        folders[:] = sorted(d for d in folders if not _link(Path(base, d)))
        for name in sorted(files):
            p = Path(base, name)
            if p.suffix.lower() in EXTENSIONS and not _link(p) and p.is_file():
                yield p


def _link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                              & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def features(doc, reverse=False):
    """Pregame annotations only. Never send these with a player's visibility stream."""
    layout, marks = doc["scenario"]["map"], doc["markers"]
    w = len(layout["rows"][0])

    def point(p):
        return [w - p[0], p[1]] if reverse else p

    extra = {}
    whales = whale_markers(doc)
    if whales:
        extra["whales"] = [dict(a, pos=point(a["pos"])) for a in whales]
    return dict(**extra, heights=[row[::-1] if reverse else row for row in layout["heights"]],
                terrainIds=[row[::-1] if reverse else row for row in doc.get("terrainIds", [])],
                terrainLayers=[[w - 1 - x if reverse else x, y, k] for x, y, k in marks.get("terrainLayers", [])],
                relics=[point(p) for p in marks["relics"]],
                animals=[[a[0], point(a[1])] for a in marks["animals"]],
                sites=[[n["source"], n["amount"], point(n["pos"])] for n in doc["scenario"]["nodes"]],
                units=[[u["owner"], u["kind"], point(u["pos"])] for u in doc["scenario"]["units"]])


def preview(doc):
    """Also works for unsupported, display-only maps. No game code is run here."""
    if doc["source"].get("generated") is False:
        return None
    cfg = doc["scenario"]
    annotations = {k: doc["markers"][k] for k in ("neutralBuildings", "gates") if doc["markers"].get(k)}
    return dict(rules=doc["rules"], rows=cfg["map"]["rows"], **features(doc),
                **annotations,
                forest=[[math.floor(n) for n in row["pos"]] for row in cfg["nodes"] if row["blocks"]],
                resources=[[row["kind"], row["pos"]] for row in cfg["nodes"] if not row["blocks"]],
                spawns=list(doc["starts"].items()), civs=[row["civ"] for row in cfg["slots"]])


def summary(doc, identity, name, *, worker=None):
    cfg, marks = doc["scenario"], doc["markers"]
    rows, heights = cfg["map"]["rows"], cfg["map"]["heights"]
    # This is an inspection result. Never add villagers to the map document
    # or give these pre-game counts to the controller.
    villagers = Counter(u["owner"] for u in cfg["units"] if u["kind"] == worker)
    by_seat = {str(s["id"]): villagers[s["id"]] for s in cfg["slots"]} if worker else None
    supply = Counter()
    for node in cfg["nodes"]:
        supply[node["kind"]] += node["amount"]
    counts = dict(units=len(cfg["units"]), nodes=len(cfg["nodes"]),
                  trees=sum(bool(n["blocks"]) for n in cfg["nodes"]),
                  relics=len(marks["relics"]), animals=len(marks["animals"]),
                  water=sum(r.count("~") for r in rows), fords=sum(r.count("=") for r in rows))
    return dict(id=identity, name=name, width=len(rows[0]), height=len(rows), source=doc["source"],
                levels=[min(map(min, heights)), max(map(max, heights))],
                players=doc["source"].get("players", len(cfg["slots"])), slots=cfg["slots"],
                counts=counts, workersBySeat=by_seat, supply=dict(supply), **offshore_stock(doc),
                blocked=any(i["level"] == "block" for i in doc["issues"]), issues=doc["issues"],
                tags=tag_map(doc), trainingEligible=False, rules=doc["rules"],
                **({"effectiveRules": doc["effectiveRules"]} if "effectiveRules" in doc else {}))


class Library:
    def __init__(self, profile, data_dir=None):
        self.profile = profile
        self.root = base_directory(data_dir).absolute() / "maps"
        self._lock = RLock()
        self._cards = OrderedDict()

    def _path(self, identity):
        if not isinstance(identity, str) or not IDENTITY.fullmatch(identity):
            raise ValueError("无效的地图指纹")
        path = self.root / (identity + ".json")
        if _link(path) or _link(self.root):
            raise ValueError("地图库不接受链接")
        return path

    def _bytes(self, identity):
        path = self._path(identity)
        try:
            with path.open("rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                if size > MAX_DOC:
                    raise ValueError("地图文件超出限制")
                # Bound allocations to the open file, not the maximum map size.
                data = stream.read(size + 1)
                if len(data) != size:
                    raise ValueError("读取时地图大小发生变化，请重试")
            return data
        except FileNotFoundError:
            raise ValueError("缺少已绑定的地图，请导入原文件并核对指纹") from None

    def _decode(self, identity, data):
        try:
            record = json.loads(data)
            doc = record["document"]
            if (key(doc) != identity or doc["schema"] != SCHEMA or doc["revision"] != PROJECTION
                    or doc["trainingEligible"] is not False):
                raise ValueError("地图内容、版本或指纹不符")
            if doc["rules"] != self.profile.rules.fingerprint:
                raise ValueError("地图使用了另一转换档，请使用原档或重新导入")
            return doc, filename(record["name"])
        except (TypeError, KeyError, RecursionError, json.JSONDecodeError):
            raise ValueError("地图记录不完整，不能使用") from None

    def _read(self, identity):
        return self._decode(identity, self._bytes(identity))

    def _card(self, identity):
        """Cache small list summaries only. Even equal-length rewrites with
        restored timestamps must be noticed. Detail and play always decode."""
        data = self._bytes(identity)
        revision = (self.profile.rules.fingerprint, hashlib.sha256(data).digest())
        with self._lock:
            known = self._cards.get(identity)
            if known and known[0] == revision:
                self._cards.move_to_end(identity)
            else:
                known = None
        if known:
            return deepcopy(known[1])
        doc, name = self._decode(identity, data)
        card = summary(doc, identity, name, worker=self.profile.options.get("worker"))
        if len(canonical(card)) <= MAX_CARD:
            with self._lock:
                self._cards[identity] = (revision, deepcopy(card))
                self._cards.move_to_end(identity)
                while len(self._cards) > MAX_CARDS:
                    self._cards.popitem(last=False)
        return card

    def get(self, identity):
        return self._read(identity)[0]

    def worker_access(self, identity):
        """Optional referee comparison. Neither the cards nor the AI contain it."""
        from .access import opening_access
        doc = self.get(identity)
        if any(i["level"] == "block" for i in doc["issues"]):
            raise ValueError("地图含阻塞项，无法计算开局村民通路")
        world = create(doc, self.profile, seed=0, duration=1)
        examples = {}
        result = opening_access(world, doc["starts"], doc["scenario"]["nodes"], self.profile.options["worker"],
                                examples=examples)
        return dict(id=identity, trainingEligible=False, clearingExamples=examples, **result)

    def describe(self, identity, *, detail=False):
        doc, name = self._read(identity)
        result = summary(doc, identity, name, worker=self.profile.options.get("worker"))
        if detail:
            result["preview"] = preview(doc)
        return result

    def listing(self):
        maps, errors = [], []
        if _link(self.root):
            raise ValueError("地图库不接受链接")
        for path in sorted(self.root.glob("*.json")):
            if IDENTITY.fullmatch(path.stem):
                try:
                    # Do not let a long scan evict its own hot prefix every time.
                    read = self._card if len(maps) < MAX_CARDS else self.describe
                    maps.append(read(path.stem))
                except (OSError, ValueError) as exc:
                    errors.append(dict(id=path.stem, message=str(exc)[:240]))
        return dict(maps=maps, errors=errors, formats=EXTENSIONS)

    def add(self, name, data, *, base_terrain=False, amounts_from=None, **options):
        ext = Path(filename(name)).suffix.lower()
        if not data or len(data) > MAX_BINARY:
            raise ValueError("文件为空或超过 64 MiB")
        if type(base_terrain) is not bool or base_terrain and ext != ".aoe2scenario":
            raise ValueError("基础地形解释仅适用于编辑器场景")
        if amounts_from is not None and ext != ".aoe2scenario":
            raise ValueError("只有固定场景可选择储量录像")
        if ext == ".rms":
            from .rms import generate
            doc = generate(name, data, self.profile, **options)
        elif options:
            raise ValueError("固定地图不接受生成参数")
        elif amounts_from is not None:
            from .quantities import project_with_amounts
            donor = self.get(amounts_from)
            doc = project_with_amounts(read_binary(data, ext), self.profile, amounts_from, donor,
                                       base_terrain=base_terrain)
        else:
            doc = project(read_binary(data, ext), self.profile, base_terrain=base_terrain)
        return self.store(name, doc)

    def store(self, name, doc):
        filename(name)
        if not any(i["level"] == "block" for i in doc["issues"]):
            try:
                create(doc, self.profile, seed=0, duration=1)
            except (ArithmeticError, ValueError, KeyError, TypeError) as exc:
                doc["issues"].append(opening_error(exc))
        identity = key(doc)
        path = self._path(identity)
        data = canonical(dict(document=doc, name=name))
        if len(data) > MAX_DOC:
            raise ValueError("地图记录超过本机地图库上限")
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            if path.exists():
                return self.describe(identity)
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False, suffix=".part") as temp:
                try:
                    temp.write(data)
                    temp.close()
                    os.replace(temp.name, path)
                finally:
                    Path(temp.name).unlink(missing_ok=True)
        return summary(doc, identity, name, worker=self.profile.options.get("worker"))
