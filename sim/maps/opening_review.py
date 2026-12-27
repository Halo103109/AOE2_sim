"""Optional comparison at tick zero. Never used by generation, play or training."""
from collections import Counter

from .setup import create, resource_tag, tag_map


def _registration(source, generated):
    """Compare iteration order separately from the handles bound to each entity."""
    return dict(count=len(source),
                orderChanged=sum(a != b for a, b in zip(source.values(), generated.values(), strict=True)),
                idChanged=sum(generated.get(uid) != value for uid, value in source.items()))


def _units(world):
    return {uid: (u.owner, u.kind, u.pos) for uid, u in world.units.items()}


def _nodes(world, doc):
    # Harvest sources live outside Node. reset() registers the scenario rows in order.
    return {uid: (n.kind, n.pos, n.amount, n.medium, row["source"], row["blocks"])
            for (uid, n), row in zip(world.nodes.items(), doc["scenario"]["nodes"], strict=True)}


def _animals(left, right, a, b):
    def locations(world, group):
        return Counter((world.nodes[uid].pos, name) for uid, name in group.items())
    return dict(atPositionsEqual=locations(left, a) == locations(right, b), byIdEqual=a == b)


def _keepers(world):
    if not world.livestock:
        return {}
    return {uid: animal.keeper for uid, animal in world.livestock.animals.items()}


def compare_openings(doc, ref, diff, profile):
    """Hold editor stocks and civilizations fixed without transferring any object.

    Compare only independently matching geometry, player layout and projected
    placements. Per-seat handles may change even when every position agrees.
    A matching world checksum does not compare the controllers or certify DE.
    """
    result = dict(measured=False, condition="editor_civs_and_stock", trainingEligible=False,
                  deSeedParity="not_verified", tick=0, seed=771, limitSeconds=120)
    terrain = ("terrainIdChanged", "passabilityChanged", "heightChanged", "forestChanged")
    if (any(diff[k] != 0 for k in terrain) or not diff["startsEqual"] or not diff["animalPlacementsEqual"]
            or not diff["relicsEqual"] or any(any(diff[k].values()) for k in ("units", "projectedResourcesWithAmounts"))):
        return dict(result, reason="different_layout")
    if (diff["missingSeats"] or diff["extraSeats"] or not diff["teamRelationsEqual"]
            or any(row["field"] not in ("civ", "stock") for row in diff["slotDifferences"])):
        return dict(result, reason="different_settings")

    baseline = {row["id"]: row for row in ref["scenario"]["slots"]}
    result["unresolvedCivs"] = [sid for sid, row in baseline.items() if not row["civ"]]
    slots = [dict(row, civ=baseline[row["id"]]["civ"], stock=list(baseline[row["id"]]["stock"]))
             for row in doc["scenario"]["slots"]]
    # create() owns a deep copy. Neither comparison input nor its stored key changes.
    probe = dict(doc, scenario=dict(doc["scenario"], slots=slots))
    try:
        a = create(ref, profile, seed=result["seed"], duration=result["limitSeconds"])
        b = create(probe, profile, seed=result["seed"], duration=result["limitSeconds"])
    except (ArithmeticError, KeyError, ValueError, TypeError) as exc:
        return dict(result, reason="opening_rejected", detail=str(exc)[:180])

    result.update(measured=True, worldChecksumEqual=a.checksum() == b.checksum(),
                  mapTagEqual=tag_map(ref) == tag_map(doc), resourceTagEqual=resource_tag(ref) == resource_tag(doc),
                  units=_registration(_units(a), _units(b)),
                  nodes=_registration(_nodes(a, ref), _nodes(b, probe)),
                  herds=_animals(a, b, _keepers(a), _keepers(b)),
                  prey=_animals(a, b, a.fixed_prey, b.fixed_prey))
    different, reordered = [], []
    for seat in a.players:
        # Omit the public handle and compare only this seat's observed sites.
        left = [r[1:] for r in a.observe(seat).resources]
        right = [r[1:] for r in b.observe(seat).resources]
        if Counter(left) != Counter(right):
            different.append(seat)
        elif left != right:
            reordered.append(seat)
    result.update(visibleResourcesChanged=different, visibleResourcesReordered=reordered)
    return result
