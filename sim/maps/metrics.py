"""Map measurements. Geometric similarity never grants training or DE seed parity."""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations, product
import math

from .access import opening_access
from .projection import key, layer_difference, offshore_stock, whale_markers
from .setup import create, opening_error


def _forest(cfg):
    return {tuple(map(math.floor, n["pos"])) for n in cfg["nodes"] if n["blocks"]}


def _woodline(cfg):
    """Count 4-connected stands and edges that border an in-bounds non-tree land tile."""
    rows = cfg["map"]["rows"]
    w, h = len(rows[0]), len(rows)
    trees = _forest(cfg)
    seen = set()
    edges = count = largest = 0
    for root in trees:
        if root in seen:
            continue
        seen.add(root)
        stack = [root]
        count += 1
        size = 0
        while stack:
            x, y = stack.pop()
            size += 1
            for i, j in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
                if (i, j) in trees:
                    if (i, j) not in seen:
                        seen.add((i, j))
                        stack.append((i, j))
                elif 0 <= i < w and 0 <= j < h and rows[j][i] in ".=":
                    edges += 1
        largest = max(size, largest)
    return dict(forestTiles=len(trees), woodlineEdges=edges, stands=count, largestStand=largest)


def _geometry(doc):
    cfg = doc["scenario"]
    rows, heights = cfg["map"]["rows"], cfg["map"]["heights"]
    grade = Counter()
    for y, row in enumerate(heights):
        for x, n in enumerate(row):
            if x:
                grade[abs(row[x-1]-n)] += 1
            if y:
                grade[abs(heights[y-1][x]-n)] += 1
    return dict(width=len(rows[0]), height=len(rows), players=len(cfg["slots"]),
                terrain=dict(Counter("".join(rows))), elevations=dict(Counter(z for row in heights for z in row)),
                grade=dict(grade), slopeFraction=round(1-grade[0]/sum(grade.values()), 6),
                **_woodline(cfg))


def _resource_metrics(doc):
    cfg = doc["scenario"]
    totals = Counter()
    for item in cfg["nodes"]:
        totals[item["source"]] += item["amount"]
    seats, distances = {}, defaultdict(list)
    for k, home in doc["starts"].items():
        nearest, nearby = {}, Counter()
        for item in cfg["nodes"]:
            d = math.dist(home, item["pos"])
            source = item["source"]
            nearest[source] = min(d, nearest.get(source, math.inf))
            if d <= 15:
                nearby[source] += item["amount"]
        for group, d in nearest.items():
            distances[group].append(d)
        seats[k] = dict(nearest={g: round(v, 3) for g, v in nearest.items()}, supplyWithin15=dict(nearby),
                        elevation=cfg["map"]["heights"][int(home[1])][int(home[0])])
    gap = {name: round(max(ds)-min(ds), 3) for name, ds in distances.items()}
    supply_gap = {}
    for name in totals:
        values = [s["supplyWithin15"].get(name, 0) for s in seats.values()]
        if values:
            supply_gap[name] = max(values)-min(values)
    return dict(seats=seats, supply=dict(totals), nearestSpread=gap, supplySpreadWithin15=supply_gap)


def _paths(doc, world):
    # One reproducible path query from each base's nearest free land cell
    # to within 3 tiles of another base. Includes buildings and live trees.
    grid = world.grid
    result = []
    for (i, a), (j, b) in combinations(sorted(doc["starts"].items()), 2):
        cells = grid.around(a, 4, "land")
        route = grid.route(cells[0], b, "land", 3) if cells else []
        length = math.fsum(math.dist(p, q) for p, q in zip([*cells[:1], *route], route))
        result.append(dict(seats=[int(i), int(j)], straight=round(math.dist(a, b), 3),
                           reachable=bool(route), path=round(length, 3) if route else None))
    return result


def _slot_delta(first, second):
    """Report exact setup differences separately from equivalent team labels."""
    left = {s["id"]: s for s in first}
    right = {s["id"]: s for s in second}
    shared = sorted(left.keys() & right.keys())
    changes = []
    for seat in shared:
        for field in ("team", "civ", "age", "stock", "cap"):
            a, b = left[seat][field], right[seat][field]
            if a != b:
                changes.append(dict(seat=seat, field=field, value=a, reference=b))

    def allied(rows, a, b):
        team = rows[a]["team"]
        return bool(team and team == rows[b]["team"])

    same = None
    if len(shared) >= 2 and left.keys() == right.keys():
        same = all(allied(left, a, b) == allied(right, a, b) for a, b in combinations(shared, 2))
    return dict(slotDifferences=changes, teamRelationsEqual=same,
                missingSeats=sorted(right.keys()-left.keys()), extraSeats=sorted(left.keys()-right.keys()))


def _wall_offsets(doc):
    """Only compare shapes relative to unambiguous bases. Never move an object."""
    starts = doc["starts"]
    if (set(starts) != {str(s["id"]) for s in doc["scenario"]["slots"]}
            or any(i["code"] == "many_bases" for i in doc["issues"])):
        return None
    result = Counter()
    for unit in doc["scenario"]["units"]:
        if unit["kind"] == "wall":
            x, y = unit["pos"]
            a, b = starts[str(unit["owner"])]
            result[unit["owner"], "wall", x-a, y-b] += 1
    for gate in doc["markers"].get("gates", ()):
        if not gate["size"]:
            return None
        x, y = gate["pos"]
        a, b = starts[str(gate["owner"])]
        result[gate["owner"], gate["id"], x-a, y-b, *gate["size"]] += 1
    return result


def _diff(doc, ref):
    first, second = doc["scenario"], ref["scenario"]
    a, b = first["map"], second["map"]
    equal = (len(a["rows"]), len(a["rows"][0])) == (len(b["rows"]), len(b["rows"][0]))
    def changed(f1, f2):
        if not equal or not f1 or not f2:
            return None
        return sum(u != v for p, q in zip(f1, f2) for u, v in zip(p, q))

    def resources(cfg):
        return Counter((n["source"], *n["pos"], n["blocks"]) for n in cfg["nodes"])

    def amounts(cfg):
        return Counter((n["source"], *n["pos"], n["amount"], n["blocks"]) for n in cfg["nodes"])

    def animals(data):
        return Counter((a[0], *a[1], a[2], a[3]) for a in data["markers"]["animals"])

    def markers(data, field):
        return Counter((o["id"], o.get("owner"), *o["pos"], *(o["size"] or ()))
                       for o in data["markers"].get(field, ()))

    def counts(side):
        return dict(Counter(str(k[0]) for k in side.elements()))

    def actors(cfg):
        return Counter((u["owner"], u["kind"], *u["pos"]) for u in cfg["units"])

    def errors(function):
        lhs, rhs = function(first), function(second)
        return dict(extra=sum((lhs-rhs).values()), missing=sum((rhs-lhs).values()))

    seed, other = doc["source"].get("seed"), ref["source"].get("seed")
    eligible = (equal and seed is not None and seed == other and len(first["slots"]) == len(second["slots"])
                and doc["source"]["format"] == "rms" and ref["source"]["format"] == "aoe2record")
    extra = {}
    for field in ("neutralBuildings", "gates"):
        placed, observed = markers(doc, field), markers(ref, field)
        if placed or observed:
            # Count by form. Location comparisons include seat and measured
            # dimensions, never inferred lock state or capture behavior.
            extra[field] = dict(generated=counts(placed), reference=counts(observed),
                                extra=sum((placed-observed).values()), missing=sum((observed-placed).values()))
    lhs, rhs = whale_markers(doc), whale_markers(ref)
    if lhs or rhs:
        def offshore(items):
            return Counter((a["owner"], *a["pos"]) for a in items)
        left, right = offshore(lhs), offshore(rhs)
        # Absence and unknown quantity are different outcomes. Do not treat
        # two editor maps with no measured stock as a successful gold match.
        same = None
        if all(a["gold"] is not None for a in lhs + rhs):
            def inventory(items):
                return Counter((a["owner"], *a["pos"], a["gold"]) for a in items)
            same = inventory(lhs) == inventory(rhs)
        extra["whales"] = dict(missing=(right-left).total(), extra=(left-right).total(), goldEqual=same)
    if "gates" in extra:
        left, right = _wall_offsets(doc), _wall_offsets(ref)
        extra["wallOffsetsFromBases"] = None
        if left is not None and right is not None and doc["starts"].keys() == ref["starts"].keys():
            extra["wallOffsetsFromBases"] = dict(matched=(left & right).total(), extra=(left-right).total(),
                                                 missing=(right-left).total())
    # A simulated editor opening can use projected amounts. They are not
    # observations. Only a separately matched recording can supply those.
    editor = ref["source"]["format"] == "aoe2scenario" and not ref["source"].get("resourceRecord")
    quantities = errors(amounts)
    return dict(reference=key(ref), referenceBuild=ref["source"].get("build"), referenceSeed=other, **extra,
                sameDimensions=equal, comparableSeedAndSize=eligible,
                passabilityChanged=changed(a["rows"], b["rows"]), heightChanged=changed(a["heights"], b["heights"]),
                terrainIdChanged=changed(doc.get("terrainIds"), ref.get("terrainIds")),
                terrainLayersChanged=(layer_difference(doc["markers"].get("terrainLayers"),
                                                       ref["markers"].get("terrainLayers")) if equal else None),
                forestChanged=len(_forest(first) ^ _forest(second)) if equal else None,
                resources=errors(resources), resourcesWithAmounts=None if editor else quantities,
                projectedResourcesWithAmounts=quantities, units=errors(actors),
                startsEqual=doc["starts"] == ref["starts"], slotsEqual=first["slots"] == second["slots"],
                **_slot_delta(first["slots"], second["slots"]),
                animalPlacementsEqual=animals(doc) == animals(ref),
                relicsEqual=sorted(doc["markers"]["relics"]) == sorted(ref["markers"]["relics"]))


def measure(doc, reference=None, *, profile, examples=None):
    blocked = any(i["level"] == "block" for i in doc["issues"])
    layout = doc["source"].get("generated", True)
    info = dict(id=key(doc), source=doc["source"], geometry=_geometry(doc) if layout else None,
                trainingEligible=False, deSeedParity="not_verified", blocked=blocked, **offshore_stock(doc))
    if blocked:
        info["issues"] = doc["issues"]
    else:
        try:
            world = create(doc, profile, seed=0, duration=1)
            paths = _paths(doc, world)
        except (ArithmeticError, ValueError, KeyError, TypeError) as exc:
            # Comparisons project raw inputs without writing to a Library.
            # Give the same placement diagnostic as an ordinary import.
            info.update(blocked=True, issues=[*doc["issues"], opening_error(exc)])
        else:
            info.update(**_resource_metrics(doc), paths=paths)
            info["workerAccess"] = opening_access(world, doc["starts"], doc["scenario"]["nodes"],
                                                   profile.options["worker"], examples=examples)
    if reference is not None and layout and reference["source"].get("generated", True):
        info["comparison"] = _diff(doc, reference)
    return info


def sweep(maps, args, data, deps):
    """Repeat every requested generation twice. Do not write any training rows or library entries."""
    from .rms import generate
    if args.file.suffix.lower() != ".rms":
        raise ValueError("多种子对照仅支持 .rms 文件")
    def axis(value):
        return list(dict.fromkeys(int(n) for n in value.split(",")))
    axes = axis(args.seeds), axis(args.players), axis(args.sizes)
    if math.prod(map(len, axes)) > 128:
        raise ValueError("一次最多对照 128 个组合")
    reference = maps.get(args.reference) if args.reference else None
    rows = []
    for seed, players, size in product(*axes):
        options = dict(seed=seed, players=players, size=size, dependencies=deps,
                       team_positions=not args.no_team_positions, editor_order=args.editor_order)
        doc = generate(args.file.name, data, maps.profile, **options)
        other = generate(args.file.name, data, maps.profile, **options)
        metrics = measure(doc, reference, profile=maps.profile)
        # A stable error report is not a successful deterministic generation.
        metrics["repeatIdentical"] = key(doc) == key(other) if doc["source"]["generated"] else None
        rows.append(metrics)
    return dict(runs=rows, trainingEligible=False)


def _difference(sample, reference):
    """Generated minus observed. Omit unavailable resource and route measurements."""
    a, b = sample["geometry"], reference["geometry"]
    if not a or not b or sample["blocked"] or reference["blocked"]:
        return None

    def delta(row, other):
        return {k: round(row[k]-other[k], 6) for k in sorted(row.keys() & other.keys())}

    left = sample["workerAccess"]["supplySpreadWithin15"]
    right = reference["workerAccess"]["supplySpreadWithin15"]
    factors = ("slopeFraction", "forestTiles", "woodlineEdges", "stands", "largestStand")
    return dict(geometry={k: round(a[k]-b[k], 6) for k in factors},
                nearestSpread=delta(sample["nearestSpread"], reference["nearestSpread"]),
                supplySpreadWithin15=delta(sample["supplySpreadWithin15"], reference["supplySpreadWithin15"]),
                reachableSpreadWithin15=delta(left, right) if left is not None and right is not None else None,
                nearestBySeat={k: delta(seat["nearest"], reference["seats"][k]["nearest"])
                               for k, seat in sample["seats"].items() if k in reference["seats"]},
                reachablePairs=sum(p["reachable"] for p in sample["paths"])
                               - sum(p["reachable"] for p in reference["paths"]))


def compare_recordings(profile, name, data, deps, recordings, *, read=None, capture=None, team_positions=None,
                       editor_order=False):
    """A read-only comparison, independent of the contents of any user library.

    Each input must be paired by the user. An RMS map ID or a numeric seed does
    not prove that a recording was created with these script and dependency bytes.
    """
    if team_positions is not None and type(team_positions) is not bool:
        raise ValueError("固定队伍位置应为布尔值，或留空逐份读取录像")
    inputs = ((label, item, None) for label, item in recordings)
    return _compare(profile, name, data, deps, inputs, read, editor=False, capture=capture,
                    team_positions=team_positions, editor_order=editor_order)


def _editor_placements(doc, ref):
    """Compare multiplicities independently of coordinates, using the same physical seats."""
    def counts(map_doc):
        cfg = map_doc["scenario"]
        return {
            "terrain": Counter(k for row in map_doc["terrainIds"] for k in row),
            "units": Counter(f"{u['owner']}/{u['kind']}" for u in cfg["units"]),
            "resources": Counter(n["source"] for n in cfg["nodes"]),
            "animals": Counter(f"{a[2]}/{a[3]}" for a in map_doc["markers"]["animals"]),
            "relics": Counter({"relic": len(map_doc["markers"]["relics"])}),
        }

    first, second = counts(doc), counts(ref)
    totals = {}
    for label, values in first.items():
        recorded = second[label]
        totals[label] = {str(k): dict(generated=values[k], reference=recorded[k], delta=values[k]-recorded[k])
                         for k in sorted(values.keys() | recorded.keys())}
    starts, original = doc["starts"], ref["starts"]
    shifts = {s: round(math.dist(starts[s], original[s]), 3) if s in starts and s in original else None
              for s in sorted(starts.keys() | original.keys())}
    # Translation and whole-map rotation may move every start without changing
    # the spacing between bases. A peer can be an ally. Never infer a missing TC.
    def nearest(doc):
        seats = doc["starts"]
        if (len(seats) < 2 or len(seats) != len(doc["scenario"]["slots"])
                or any(i["code"] == "many_bases" for i in doc["issues"])):
            return None
        return {s: round(min(math.dist(p, q) for t, q in seats.items() if t != s), 3)
                for s, p in seats.items()}

    gap = dict(generated=nearest(doc), reference=nearest(ref))
    # Same dimensions. Moving one cell between terrain types changes two bins.
    mismatch = sum((first["terrain"]-second["terrain"]).values())
    return dict(projectedCounts=totals, startShiftBySeat=shifts, nearestStartBySeat=gap,
                terrainCountMismatch=mismatch)


def _land_at_reference_starts(profile, name, data, deps, opts, ref):
    """Measure only the land pass, conditional on the observed TC coordinates.

    Do not let reference data enter generate(), object placement, map storage
    or the ordinary same-seed comparison. The start draw is still consumed.
    """
    from .projection import Issues
    from .rms import Builder
    from .rms_parser import Reader

    size, count, seed = opts["size"], opts["players"], opts["seed"]
    issues = Issues()
    program = Reader(name, data, deps or {}, seed & 0xffffffff, count, size, issues).parse()
    if any(i["level"] == "block" for i in issues.output()):
        return dict(measured=False, reason="blocked_script")
    terrain = [b for b in program.blocks if b.name != "create_object"]
    if (program.cliffs or sum(b.name == "create_player_lands" for b in terrain) != 1
            or any(b.name != "create_player_lands" and
                   (b.name != "create_land" or "land_position" not in b.attributes
                    or "assign_to_player" in b.attributes) for b in terrain)):
        return dict(measured=False, reason="other_terrain_passes")
    homes = [b.attributes for b in program.blocks if b.name == "create_object" and b.number == 109]
    allowed = {"set_place_for_every_player", "max_distance_to_players", "actor_area", "actor_area_radius",
               "number_of_objects"}
    if (len(homes) != 1 or homes[0].keys() - allowed or not homes[0].get("set_place_for_every_player")
            or homes[0].get("max_distance_to_players") != 0 or homes[0].get("number_of_objects", 1) != 1):
        return dict(measured=False, reason="unspecified_centre")
    # Use the mapped seats. Reject alternate base types, garrisons, missing,
    # off-grid or multiple anchors rather than guessing which one is a home.
    bases = [u for u in ref["scenario"]["units"] if u["kind"] == profile.options["base"]]
    labels = {"o"+str(o["ref"]) for o in ref["original"]["objects"]
              if o["id"] == 109 and o["owner"] and o.get("status", 2) == 2 and o.get("garrison", -1) == -1}
    if (len(bases) != count or len(labels) != count
            or {u["owner"] for u in bases} != set(range(1, count+1))
            or {u["label"] for u in bases} != labels
            or any(not float(v).is_integer() or not 0 <= v < size for u in bases for v in u["pos"])):
        return dict(measured=False, reason="ambiguous_reference")
    centres = {u["owner"]: tuple(map(int, u["pos"])) for u in bases}

    class LandProbe(Builder):
        def origins(self, areas):
            super().origins(areas)
            for area in areas:
                if area.owner is not None:
                    area.origin = centres[area.owner]

    trial = LandProbe(program, size, count, seed, profile, issues, opts["teams"],
                      team_positions=opts.get("team_positions", True))
    try:
        trial.land_pass(terrain, {})
    except ValueError as exc:
        return dict(measured=False, reason="invalid_reference_placement", detail=str(exc)[:200])
    tiles = ref["terrainIds"]
    measured = Counter(k for row in tiles for k in row)
    placed = Counter(k for row in trial.tiles for k in row)
    changed = sum(a != b for p, q in zip(trial.tiles, tiles, strict=True) for a, b in zip(p, q, strict=True))
    return dict(measured=True, condition="observed_town_centres", terrainIdChanged=changed,
                terrainCountMismatch=sum((measured-placed).values()), deSeedParity="not_verified",
                trainingEligible=False)


def compare_scenarios(profile, name, data, deps, scenes, *, read=None, capture=None, team_positions=True,
                      editor_order=False):
    """Compare editor exports against declared RMS seeds, without guessing file provenance."""
    return _compare(profile, name, data, deps, scenes, read, editor=True, capture=capture,
                    team_positions=team_positions, editor_order=editor_order)


def _editor_alliances(players):
    """Keep the file's seat numbers. Only rows of active players were read."""
    active = {p["id"] for p in players}
    pairs = {(p["id"], other) for p in players
             for other, relation in enumerate(p["diplomacy"][:8], 1)
             if p["id"] != other and relation == 0}
    one_way = sorted([a, b] for a, b in pairs if b in active and (b, a) not in pairs)
    unused = sorted([a, b] for a, b in pairs if b not in active)
    if one_way or unused:
        return dict(activeSeats=sorted(active), oneWayAllies=one_way, alliesOutsideActive=unused)
    return None


def _recorded_positions(raw, override):
    # The parser decodes three distinct lobby switches. Neither diplomacy
    # nor an adjacent flag can substitute for missing fixed positions.
    lobby = raw.get("recordingLobby")
    if not isinstance(lobby, dict):
        lobby = {}
    flags = {k: lobby[k] if type(lobby.get(k)) is bool else None
             for k in ("teamPositions", "teamTogether", "lockTeams")}
    recorded = flags["teamPositions"]
    if override is None:
        choice = "recording" if recorded is not None else "missing"
        return recorded, dict(**flags, positionSource=choice, overrideDiffers=None)
    differs = None if recorded is None else recorded != override
    return override, dict(**flags, positionSource="override", overrideDiffers=differs)


def _compare(profile, name, data, deps, inputs, read, *, editor, capture, team_positions, editor_order):
    from .binary import read_binary
    from .projection import project
    from .rms import generate
    if type(editor_order) is not bool:
        raise ValueError("编辑器登记顺序选项无效")
    rows = []
    for index, (label, item, declared) in enumerate(inputs):
        row = dict(file=label, settings=None, reference=None, scriptMatch="not_verified",
                   deSeedParity="not_verified", repeatIdentical=None, generated=None, delta=None)
        rows.append(row)
        if editor:
            row.update(seedSource="declared", declaredSeed=declared, referenceAmounts="not_observed")
            if type(declared) is not int or not -(2**31) <= declared < 2**31:
                row["error"] = "请为每个场景提供有符号 32 位整数地图种子"
                continue
        try:
            raw = read(item) if read is not None else item
            source_data = read_binary(raw, ".aoe2scenario" if editor else ".aoe2record")
            ref = project(source_data, profile)
            original_cuts = {} if capture else None
            info = measure(ref, profile=profile, examples=original_cuts)
        except (OSError, ValueError, RecursionError) as exc:
            kind = "场景" if editor else "录像"
            row["error"] = f"{kind}读取或转换失败 · {str(exc)[:240]}"
            continue
        source = ref["source"]
        width, height = info["geometry"]["width"], info["geometry"]["height"]
        seed = declared if editor else source["seed"]
        opts = dict(seed=seed, players=info["geometry"]["players"], size=width,
                    teams=[s["team"] for s in ref["scenario"]["slots"]], team_positions=team_positions)
        if editor_order:
            opts["editor_order"] = True
        row.update(settings=opts, reference=info)
        if editor:
            warnings = _editor_alliances(source_data.get("players", ()))
            if warnings:
                row["editorDiplomacy"] = warnings
        else:
            opts["team_positions"], row["recordingLobby"] = _recorded_positions(source_data, team_positions)
        del raw, source_data
        if capture:
            capture(index, "reference", ref, dict(info, clearingExamples=original_cuts))
        if seed is None:
            row["error"] = "录像没有可核对的地图种子"
        elif not 2 <= opts["players"] <= 8:
            row["error"] = "比较需要 2 到 8 个活动席位"
        elif any(i["code"] in ("diplomacy", "asymmetric_teams", "team_conflict", "no_opponent")
                 for i in ref["issues"]):
            # Never present the partial partition of a one-way alliance as
            # original lobby settings. This row is not passed to generate().
            if editor:
                opts["teams"] = None
            row["error"] = ("原场景" if editor else "原录像")+"的外交无法映射到生成席位"
        elif opts["team_positions"] is None:
            row["error"] = "录像缺少固定队伍位置标记，请显式选择 --team-positions 或 --no-team-positions"
        elif width != height or not 40 <= width <= 480:
            row["error"] = "此尺寸不在 RMS 当前生成范围内"
        else:
            doc = generate(name, data, profile, dependencies=deps, **opts)
            generated_cuts = {} if capture else None
            sample = row["generated"] = measure(doc, ref, profile=profile, examples=generated_cuts)
            if doc["source"]["generated"]:
                other = generate(name, data, profile, dependencies=deps, **opts)
                row["repeatIdentical"] = key(doc) == key(other)
            if capture:
                capture(index, "generated", doc, dict(sample, clearingExamples=generated_cuts))
            row["delta"] = _difference(sample, info)
            if editor:
                # A .aoe2scenario has neither a verifiable map seed nor observed
                # resource amounts. Preserve raw source flags and keep omissions
                # visible even if both projected layouts are otherwise equal.
                comparison = sample.get("comparison")
                if comparison is not None:
                    comparison["resourcesWithAmounts"] = None
                    comparison.update(_editor_placements(doc, ref))
                    if not (sample["blocked"] or info["blocked"]):
                        from .opening_review import compare_openings
                        comparison["editorOpening"] = compare_openings(doc, ref, comparison, profile)
                    comparison["landAtReferenceStarts"] = _land_at_reference_starts(
                        profile, name, data, deps, opts, ref)
    return dict(script=name, runs=rows, failedInputs=sum("error" in row for row in rows),
                trainingEligible=False, calibrated=False)
