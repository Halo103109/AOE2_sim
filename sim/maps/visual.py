"""Write a private, stand-alone comparison. Never send these layers to an AI or replay."""
from __future__ import annotations

from array import array
from base64 import b64encode
from importlib.resources import files
import json
from pathlib import Path
import sys

from .library import preview

MAX_PAGE = 64 * 1024**2
PAYLOAD = "__MAP_COMPARISON__"


def _encode(value):
    # JSON lives inside an inert script element. Input names and diagnostics are
    # untrusted, including end tags. The viewer renders strings with textContent.
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")


def _pack(grid, code):
    pixels = array(code, (n for row in grid for n in row))
    if sys.byteorder != "little":
        pixels.byteswap()
    return b64encode(pixels).decode("ascii")


def _side(doc, info):
    """Save projections, omit raw inputs, player names and controller state."""
    source = doc["source"]
    out = {k: info[k] for k in ("id", "blocked", "geometry", "paths", "seats", "workerAccess",
                               "nearestSpread", "supplySpreadWithin15", "offshoreGold") if k in info}
    marker = ("format", "version", "build", "sha256", "parsed", "generated", "dependencies",
              "connectionVersion", "accumulateConnections", "connections", "shore", "landBoundaryVersion",
              "objectPlacement", "registrationOrder")
    out.update(source={k: source[k] for k in marker if k in source}, issues=info.get("issues", doc["issues"]))
    frame = preview(doc)
    if frame is not None:
        # DE terrain ids are 16-bit. Keep low and high bytes, even for a
        # currently unknown terrain. Do not project an ungenerated dummy grid.
        out["map"] = dict(resources=len(doc["scenario"]["nodes"]),
                          clearingExamples=info.get("clearingExamples", {}),
                          terrain=_pack(frame["terrainIds"], "H"), height=_pack(frame["heights"], "B"),
                          **{k: frame[k] for k in ("rows", "forest", "units", "spawns", "relics",
                                                  "terrainLayers", "neutralBuildings", "gates", "whales") if k in frame},
                          animals=[a[:4] for a in doc["markers"]["animals"]],
                          sites=[[n["source"], n["pos"]] for n in doc["scenario"]["nodes"] if not n["blocks"]])
    return out


class ComparisonPage:
    """Optional capture hook for both CLI comparison commands. No extra generation."""

    def __init__(self, path):
        self.path = Path(path)
        if self.path.suffix.lower() != ".html":
            raise ValueError("本机对照页请使用 .html 后缀")
        if self.path.exists() or self.path.is_symlink():
            raise ValueError("文件已存在，请给对照页指定新文件名")
        self._sides = {}
        self._size = 0

    def capture(self, index, side, doc, info):
        # Serialize each frame now. Do not retain references to whole scenarios.
        frame = _encode(_side(doc, info))
        self._size += len(frame)
        self._check_size()
        self._sides[index, side] = frame

    def _check_size(self):
        if self._size > MAX_PAGE:
            raise ValueError("本机对照页超过 64 MiB，请减少本次配对数量")

    def write(self, result):
        template = files(__package__).joinpath("compare.html").read_text(encoding="utf8")
        before, after = template.split(PAYLOAD)
        self._size += len(template.encode("utf8"))
        rows = []
        for index, row in enumerate(result["runs"]):
            fields = ("file", "settings", "error", "declaredSeed", "repeatIdentical", "editorDiplomacy",
                      "recordingLobby")
            meta = {k: row[k] for k in fields if k in row}
            meta["diff"] = (row["generated"] or {}).get("comparison")
            encoded = _encode(meta)
            self._size += len(encoded) + 12
            self._check_size()
            sides = [self._sides.get((index, side), "null") for side in ("reference", "generated")]
            rows.append("[" + ",".join([encoded, *sides]) + "]")
        header = _encode(dict(script=result["script"], trainingEligible=False, calibrated=False,
                              deSeedParity="not_verified"))
        self._size += len(header) + 6
        self._check_size()
        # Exclusive creation also covers a target that appeared during parsing.
        with self.path.open("x", encoding="utf8", newline="\n") as f:
            f.write(before)
            f.write("[" + header + ",[" + ",".join(rows) + "]]")
            f.write(after)
