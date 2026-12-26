"""Read-only audit of a pinned live-v1 catalog and its PER bindings.

Only the five inputs used by the simulator are read. No access to an installation,
scripts, replays or training data. The default report contains counts and a fixed
ram probe. --details adds local identifiers and relations, never input paths.
"""
from __future__ import annotations

from argparse import ArgumentParser
import json
from pathlib import Path

from sim import Grid, Slot, World, converted
from sim.per import Seat
from sim.per.host_catalog import Catalog, RAM_RANKS
from sim.per.host_controller import HostController
from sim.per.host_loader import load as load_script
from sim.per.sources import MappingSource
from sim.rules import Rules, digest, producers


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _read(path, pin):
    """Audit the original JSON fields, before Rules fills any absent defaults."""
    try:
        if not path.is_file():
            return "missing", None
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object)
        if not isinstance(value, dict):
            return "invalid_document", None
        if digest(value) != pin:
            return "digest_mismatch", None
    except OSError:
        return "unreadable", None
    except (ValueError, RecursionError, OverflowError):
        return "invalid_json", None
    return "matched", value


def _bindings(index, rules):
    """Validate canonical IDs separately from the many-to-one form table."""
    if index["rules_sha256"] != rules.fingerprint:
        raise ValueError("different rule set")
    for section, names, source, table, prefix in (
        ("types", rules.types, "units", "unit_keys", "id"),
        ("techs", rules.techs, "research", "tech_keys", "tech"),
    ):
        ids = {row["id"] for row in index[section].values()}
        if len(ids) != len(names) or index[section].keys() != names.keys():
            raise ValueError("missing or duplicate canonical binding")
        for name, row in index[section].items():
            raw = str(row["id"])
            if raw not in index[source] or index[table].get(prefix + raw) != name:
                raise ValueError("inconsistent canonical binding")
        if any(key not in names or not raw.startswith(prefix) or raw[len(prefix):] not in index[source]
               for raw, key in index[table].items()):
            raise ValueError("unresolved mapping")
    if index["civilizations"].keys() != rules.civilizations.keys():
        raise ValueError("different civilization set")
    for line in index["lines"].values():
        if len({row["id"] for row in line}) != len(line):
            raise ValueError("repeated ID in unit line")
        if any(row.get("key") != index["unit_keys"].get(f"id{row['id']}") for row in line):
            raise ValueError("line disagrees with form table")


def _probe(rules, book, catalog):
    """Exercise HostController itself. A missing rank must not count a shared alias twice."""
    grid = Grid.plain(48, 28)
    seat = Seat(1, grid.rows, {1: (5, 7), 2: (40, 20)})
    world = World(grid, [Slot(1, age=4), Slot(2)], rules=rules)
    world.spawn(1, "town_center", seat.home)
    world.spawn(2, "town_center", (40, 20))
    kinds = {catalog.objects[i] for i in RAM_RANKS if catalog.objects.get(i) in rules.types}
    for n, kind in enumerate(sorted(kinds)):
        world.spawn(1, kind, (12.5 + n * 2, 7.5))
    codes = (*RAM_RANKS, -291)
    facts = " ".join(f"(up-get-fact unit-type-count {code} {goal})"
                     for goal, code in enumerate(codes, 1))
    program = load_script(MappingSource({"audit": f"(defrule (true) => {facts})".encode()}), "audit")
    ai = HostController(program, seat, rules=rules, book=book, catalog=catalog, allow_approximate=True)
    ai(world.observe(1))
    return dict(actors=len(kinds), counts={str(k): ai.goals[g] for g, k in enumerate(codes, 1)},
                unavailable_queries={str(k): n for k in codes
                                     if (n := ai.approximation_counts.get(f"unavailable:object:{k}"))})


def _civilizations(rules, index, labels):
    """Rule masks before research. Costs, producer existence and tech gates still apply."""
    rows = {}
    for name in sorted(rules.civilizations):
        civ = rules.civilizations[name]
        _, _, _, _, aliases, disabled = rules.profile(name)
        ref = index["civilizations"][name]
        if (any(str(i) not in index["units"] for i in ref["visible_units"])
                or any(str(i) not in index["research"] for i in ref["visible_techs"])):
            raise ValueError("unknown civilization tree entry")
        rows[name] = dict(id=ref["id"], script_label=name in labels,
                          visible_unit_ids=sorted(set(ref["visible_units"])),
                          visible_tech_ids=sorted(set(ref["visible_techs"])),
                          disabled_types=sorted(disabled & rules.types.keys()),
                          disabled_techs=sorted(disabled & rules.techs.keys()),
                          replacements=aliases, effects=len(civ.effects),
                          rates=len(civ.rates), on_research=sorted(key for key, _ in civ.on_research),
                          free_housing=civ.free_housing, housing=bool(civ.housing),
                          starting_supplies=len(civ.starting_supplies))
    return rows


def _roster(index, catalog, civs):
    """A form's rule alias, old row and PER ID can legitimately disagree."""
    rows = {}
    for raw, ref in index["units"].items():
        uid = int(raw)
        key = index["unit_keys"].get("id" + raw)
        per = catalog.objects.get(uid)
        rows[raw] = dict(rule=key, canonical_id=index["types"][key]["id"] if key else None,
                         row_key=ref.get("key"), available_in_rules=ref["available_in_rules"],
                         other_form_of=ref.get("other_form_of"), age=ref.get("age"),
                         producer_id=ref.get("producer_id"), exclusion=index["excluded_units"].get(raw),
                         per_type=per if per in catalog.rules.types else None,
                         visible_civs=sum(uid in c["visible_unit_ids"] for c in civs.values()))
    return rows


def _counts(rows):
    return dict(ids=len(rows), mapped=sum(r["rule"] is not None for r in rows),
                row_keys=sum(r["row_key"] is not None for r in rows),
                available_flags=sum(r["available_in_rules"] for r in rows),
                direct_per_ids=sum(r["per_type"] is not None for r in rows),
                row_disagreements=sum(r["rule"] != r["row_key"] for r in rows),
                mapped_but_excluded=sum(r["rule"] is not None and r["exclusion"] is not None for r in rows))


def _gate(spec):
    return dict(age=spec.age, producers=list(producers(spec)), requires=list(spec.requires),
                requires_any=list(spec.requires_any), min_required=spec.min_required,
                bypass_any=list(spec.bypass_any))


def _coverage(rules, index, labels, catalog, book, details):
    civs = _civilizations(rules, index, labels)
    forms = _roster(index, catalog, civs)
    visible_tech = {i for c in civs.values() for i in c["visible_tech_ids"]}
    types, techs = rules.types, rules.techs
    buildings = sum(bool(s.footprint) for s in types.values())
    ages = sum(bool(t.new_age) for t in techs.values())
    attackers = {k: s for k, s in types.items() if s.attack > 0}
    zeros = [k for k, s in attackers.items() if s.windup == 0]
    assumed = [k for k in zeros if "no_animation_delay_assumed_zero" in index["types"][k].get("notes", ())]
    lines = {k: dict(index_ids=[r["id"] for r in line], per_ids=list(catalog.object_ids(int(k))))
             for k, line in index["lines"].items()}
    missing = {i for row in lines.values() for i in row["index_ids"] if str(i) not in forms}
    result = dict(
        build=index["build"], calibrated=index["calibrated"], source_dat_verified=False,
        rules_sha256=rules.fingerprint, script_catalog_sha256=catalog.digest, index_sha256=converted.INDEX,
        openings_sha256=converted.BOOK, systems_sha256=converted.WEAPONS, civilizations_sha256=converted.CIVS,
        forms=_counts(list(forms.values())),
        tree=_counts([f for f in forms.values() if f["visible_civs"]]),
        lines=dict(listed=len(lines), per_nonempty=sum(bool(row["per_ids"]) for row in lines.values()),
                   references_outside_inventory=len(missing)),
        rules=dict(types=len(types), units=len(types) - buildings, buildings=buildings,
                   techs=len(techs), age_advances=ages, non_age_techs=len(techs) - ages,
                   research_slots=len(index["research"]), visible_tech_ids=len(visible_tech),
                   mapped_visible_tech_ids=sum("tech" + str(i) in index["tech_keys"] for i in visible_tech),
                   rule_upgrades=sum(bool(t.upgrades) for t in techs.values())),
        civilizations=dict(total=len(civs), script_labels=len(labels),
                           with_team_effect_id=sum(c.get("team_effect", -1) >= 0
                                                   for c in index["civilizations"].values()),
                           **{f"with_{k}": sum(bool(c[k]) for c in civs.values())
                              for k in ("effects", "rates", "on_research", "replacements",
                                        "disabled_types", "disabled_techs", "starting_supplies",
                                        "free_housing", "housing")}),
        combat=dict(positive_attack=len(attackers), paired_classes=sum(bool(s.attacks and s.armors)
                                                                     for s in attackers.values()),
                    zero_windup=len(zeros), assumed_zero=len(assumed),
                    missing_frame_delay=sum(index["types"][k].get("frame_delay") is None for k in attackers),
                    missing_blast_radius=sum(index["types"][k].get("blast_radius100") is None for k in attackers)),
        ram=dict(index_line=[r["id"] for r in index["lines"].get("-291", ())],
                 per_line=list(catalog.object_ids(-291)),
                 canonical_ids={str(k): forms.get(str(k), {}).get("canonical_id") for k in RAM_RANKS},
                 probe=_probe(rules, book, catalog)))
    if details:
        result["details"] = dict(
            civilizations=civs, forms=forms,
            types={k: dict(_gate(s), building=bool(s.footprint),
                           id=index["types"][k]["id"], form_id=index["types"][k].get("form_id"),
                           production_id=index["types"][k].get("production_id"),
                           notes=index["types"][k].get("notes", []),
                           zero_windup=k in zeros, assumed_zero=k in assumed) for k, s in types.items()},
            techs={k: dict(_gate(t), id=index["techs"][k]["id"], new_age=t.new_age,
                           upgrades=dict(t.upgrades)) for k, t in techs.items()},
            lines=lines, outside_inventory_ids=sorted(missing))
    return result


def audit(folder=None, *, details=False):
    """Report every failed file without echoing paths, user data or parser exceptions."""
    report = dict(schema="tools.catalog.audit.v1", status="input_error", training_eligible=False,
                  files={})
    try:
        root = Path(folder) if folder is not None else converted.directory()
    except (OSError, ValueError):
        report["failed_stage"] = "directory"
        return report
    base = (root if root is not None else Path.cwd() / "data" / "profiles") / "live-v1"
    inputs = {}
    for name, pin in (("rules.json", converted.LIVE), ("openings.json", converted.BOOK),
                      ("systems.json", converted.WEAPONS), ("lookup.json", converted.INDEX),
                      ("civilizations.json", converted.CIVS)):
        status, value = _read(base / name, pin)
        report["files"][name] = status
        if value is not None:
            inputs[name] = value
    if len(inputs) != len(report["files"]):
        return report

    # Work from the exact snapshots checked above. No optional-label fallback here.
    report["status"] = "binding_error"
    try:
        stage = "rules"
        rules = Rules.from_dict(inputs["rules.json"])
        book, index, civ = inputs["openings.json"], inputs["lookup.json"], inputs["civilizations.json"]
        stage = "mechanics"
        converted.verified("match", rules, book)
        converted.verified("arena", rules, inputs["systems.json"])
        stage = "index"
        _bindings(index, rules)
        stage = "per_catalog"
        labels = tuple(civ["labels"])
        catalog = Catalog(rules, index, civilizations=civ, labels=labels)
        stage = "coverage"
        report.update(_coverage(rules, index, labels, catalog, book, details))
    except (ValueError, KeyError, TypeError, IndexError):
        report["failed_stage"] = stage
        return report
    report["status"] = "measured"
    return report


def main(argv=None):
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--profiles", type=Path, help="parent of live-v1, defaults to AOE2_PROFILE_DIR")
    parser.add_argument("--details", action="store_true", help="include local per-object and civilization relations")
    args = parser.parse_args(argv)
    report = audit(args.profiles, details=args.details)
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report["status"] == "measured" else 1


if __name__ == "__main__":
    raise SystemExit(main())
