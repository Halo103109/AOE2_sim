"""Compare an editor opening with a DE recording locally, without a conversion profile.

Install the simulator with [maps] first. No AI, account, chat, scenery, full map
or absolute paths enter this receipt. Keep even these summaries on the device.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

from sim.maps.__main__ import read_file
from sim.maps.binary import MAX_BINARY, PACKAGES, read_binary
from sim.maps.projection import (SCENARIO_AMOUNTS, SOURCES, SOURCE_IDS, canonical, inactive_wood,
                                 layer_difference, whale_gold, whale_inventory)


def opening(path):
    ext = path.suffix.lower()
    if ext not in PACKAGES:
        raise ValueError("choose a .aoe2record or .aoe2scenario file")
    return read_binary(read_file(path, MAX_BINARY), ext)


def amounts(data):
    """Observed quantities, in simulator resource order. Never fill missing data."""
    total, missing, inactive = Counter(), Counter(), Counter()
    whales = []
    format_name = data["source"]["format"]
    for obj in data["objects"]:
        if obj["id"] == 2625:
            whales.append(whale_gold(format_name, obj))
            continue
        if inactive_wood(format_name, obj):
            inactive[obj["id"]] += 1
            continue
        source = SOURCE_IDS.get(obj["id"])
        if source is None:
            continue
        if "amount" not in obj:
            missing[obj["id"]] += 1
        else:
            total[SOURCES[source][0]] += obj["amount"]
    extra = whale_inventory(whales)
    if inactive:
        extra["excludedInactiveTrees"] = dict(inactive)
    return dict(measuredOnly=dict(total), objectsWithoutQuantity=dict(missing), **extra)


def describe(raw):
    src = raw["source"]
    return dict(
        source={k: src.get(k) for k in ("format", "sha256", "version", "parser", "build", "seed",
                                         "mapId", "triggers", "externalXS")},
        recordingLobby=raw.get("recordingLobby"),
        width=raw["width"], height=raw["height"], cells=len(raw["tiles"]),
        terrainAndHeightSha256=sha256(canonical(raw["tiles"])).hexdigest(),
        terrainLayerCounts=(dict(Counter(v for x, y, v in raw["terrainLayers"]))
                            if "terrainLayers" in raw else None),
        activeSeats=len(raw["players"]), objects=len(raw["objects"]),
        townCentersByOwner=dict(Counter(o["owner"] for o in raw["objects"] if o["id"] == 109)),
        quantities=amounts(raw))


def placements(raw):
    return Counter((obj["owner"], obj["id"], *obj["pos"]) for obj in raw["objects"])


def differences(a, b):
    def by_id(diff):
        counts = Counter()
        for (_, k, _, _), n in diff.items():
            counts[k] += n
        return dict(counts)

    same = (a["width"], a["height"]) == (b["width"], b["height"])
    def changed(k):
        if same:
            return sum(t[k] != u[k] for t, u in zip(a["tiles"], b["tiles"], strict=True))

    left, right = placements(a), placements(b)
    result = dict(sameDimensions=same, terrainCellsChanged=changed(0), heightsChanged=changed(1),
                  terrainLayersChanged=(layer_difference(a.get("terrainLayers"), b.get("terrainLayers"))
                                        if same else None),
                  sharedExactPlacements=sum((left & right).values()), onlyFirstById=by_id(left - right),
                  onlySecondById=by_id(right - left))
    if a["source"]["format"] == b["source"]["format"]:
        return result

    # Include only unambiguous, colocated resource objects with a measured
    # recording quantity. A missing entry never counts as a successful match.
    record = a if a["source"]["format"] == "aoe2record" else b
    checks = 0
    mismatch = defaultdict(Counter)
    no_estimate = Counter()
    ambiguous = 0
    for obj in record["objects"]:
        if inactive_wood("aoe2record", obj):
            continue
        oid = obj["id"]
        source = SOURCE_IDS.get(oid)
        if source is None or "amount" not in obj:
            continue
        cell = (obj["owner"], oid, *obj["pos"])
        if not left[cell] or not right[cell]:
            continue
        if left[cell] != 1 or right[cell] != 1:
            ambiguous += 1
            continue
        measured = obj["amount"]
        assumed = SCENARIO_AMOUNTS.get(oid, SOURCES[source][2])
        if assumed is None:
            no_estimate[oid] += 1
            continue
        checks += 1
        if measured != assumed:
            mismatch[oid][(assumed, measured)] += 1
    result["editorQuantityCheck"] = dict(
        compared=checks, excludedAmbiguous=ambiguous, excludedNoEstimate=dict(no_estimate),
        differing=sum(sum(rows.values()) for rows in mismatch.values()),
        mismatches=[dict(objectId=k, assumed=x, recorded=y, count=n)
                    for k, rows in sorted(mismatch.items()) for (x, y), n in sorted(rows.items())])
    return result


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("first", type=Path)
    args.add_argument("second", type=Path, nargs="?")
    paths = args.parse_args()
    try:
        first = opening(paths.first)
        receipt = dict(schema="sim.map-check.v1", first=describe(first), trainingEligible=False,
                       deSeedParity="not_verified")
        if paths.second is not None:
            second = opening(paths.second)
            receipt.update(second=describe(second), comparison=differences(first, second))
        print(json.dumps(receipt, ensure_ascii=True, indent=2, allow_nan=False))
    except (ValueError, OSError, KeyError, ArithmeticError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        print("Map check failed: " + reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
