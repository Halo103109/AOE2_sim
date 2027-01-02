"""PUBLIC STAND-IN for the joint conversion. Never evidence that Build 188329 works.

The files bundled with this repository are arranged as a live-v1 folder, and the
pinned digests are replaced inside the test process only. sim.studio itself has no
such switch: an unmodified launcher refuses this folder. All other checks still run.

Launch with ``python -B -m sim.tests.studio_standin --profiles DIR ...``.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

from sim import converted, wildlife
from sim.rules import Rules, digest
from sim.tests.test_host_civs import toy

SIM = Path(__file__).resolve().parents[1]
TITLE = "公开替身 · 非 Build 188329"
NOTICE = "PUBLIC STAND-IN DATA. Build 188329 is not verified."
STANDIN_WILDLIFE_BUILD = 999113

RULES = Rules.load(SIM / "standard.json")
BOOK = json.loads((SIM / "combined.json").read_text(encoding="utf8"))
SYSTEMS = json.loads((SIM / "examples" / "crossfire.json").read_text(encoding="utf8"))["systems"]
# Exercise the same five-document gate as production with synthetic bindings.
_TABLES = toy()
INDEX = dict(_TABLES["index"], rules_sha256=RULES.fingerprint, units={})
CIVS = dict(_TABLES["civilizations"], labels=_TABLES["labels"])
FILES = {"rules.json": SIM / "standard.json", "openings.json": BOOK, "systems.json": SYSTEMS,
         "lookup.json": INDEX, "civilizations.json": CIVS}


def _encode_release_json(doc) -> bytes:
    return (json.dumps(doc, ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("utf8")


def write(parent):
    """Create DIR/live-v1 and return its path."""
    base = Path(parent) / "live-v1"
    base.mkdir(parents=True)
    for name, data in FILES.items():
        raw = data.read_text(encoding="utf8") if isinstance(data, Path) else json.dumps(data)
        (base / name).write_text(raw, encoding="utf8")
    return base


_DEFAULT_OPENING = object()


def write_wildlife_release(
    parent,
    *,
    rules=None,
    profile=None,
    build: int = STANDIN_WILDLIFE_BUILD,
    relative_path: str | None = None,
    opening_book=_DEFAULT_OPENING,
    dat_tag: str = "public-standin-dat-v113",
    source_tag: str = "public-standin-source-v113",
    supplement_tag: str = "public-standin-supplement-v113",
    bindings_tag: str = "public-standin-bindings-v113",
    sim_verification="default",
):
    """Create a synthetic BOT PR #143-compatible ``ab.release.wildlife.v1`` folder outside ``live-v1``.

    Public synthetic stand-in data ONLY (never authentic DAT/RMS, always ``calibrated=false``
    and ``training_eligible=false``). Returns ``(release_dir, WildlifePin)``.
    """
    rules_obj = rules or RULES
    rules_sha = rules_obj.fingerprint
    rel_sub = relative_path or f"releases/{build}/wildlife-{rules_sha[:12]}"
    folder = Path(parent) / rel_sub
    folder.mkdir(parents=True, exist_ok=True)

    doc = deepcopy(profile) if profile is not None else wildlife.load()
    doc["label"] = doc.get("label", f"Build {build} / public-standin-wildlife (uncalibrated)")
    if "illustrative" in doc["label"]:
        doc["label"] = f"Build {build} / public-standin-wildlife (synthetic, uncalibrated)"
    doc["provenance"] = dict(
        kind="converted",
        build=str(build),
        rules_sha256=rules_sha,
        note=(
            f"Public synthetic stand-in wildlife release for Build {build}; "
            "uncalibrated and not training_eligible. Not original game data."
        ),
    )

    dat_sha = sha256(dat_tag.encode("utf8")).hexdigest()
    source_sha = sha256(source_tag.encode("utf8")).hexdigest()
    supplement_sha = sha256(supplement_tag.encode("utf8")).hexdigest()
    bindings_sha = sha256(bindings_tag.encode("utf8")).hexdigest()
    if opening_book is _DEFAULT_OPENING:
        actual_opening_book = BOOK
        opening_sha = digest(BOOK)
    elif opening_book is None:
        actual_opening_book = None
        opening_sha = None
    else:
        actual_opening_book = opening_book
        opening_sha = digest(opening_book)
    wildlife_sha = digest(doc)

    # Build strict coverage & summary matching BOT tools/sim_wildlife.py schemas.
    species_audit = {}
    aliases = 0
    by_behavior = Counter()
    origin_counts = Counter()
    for name, row in doc["species"].items():
        if "as" in row:
            target = row["as"]
            canon_row = doc["species"][target]
            behavior = canon_row["behavior"]
            aliases += 1
            fields_map = {
                k: dict(value=v, origin="direct_source", source_ref=f"standin:species:{name}.{k}")
                for k, v in canon_row.items()
                if k != "behavior"
            }
            species_audit[name] = dict(
                behavior=behavior,
                alias_of=target,
                alias_resolution=dict(
                    canonical=target,
                    origin="provable_derivation",
                    exported_as_alias=True,
                ),
                fields=fields_map,
            )
        else:
            behavior = row["behavior"]
            fields_map = {
                k: dict(value=v, origin="direct_source", source_ref=f"standin:species:{name}.{k}")
                for k, v in row.items()
                if k != "behavior"
            }
            species_audit[name] = dict(
                behavior=behavior,
                alias_of=None,
                fields=fields_map,
            )
        by_behavior[behavior] += 1
        for rec in fields_map.values():
            origin_counts[rec["origin"]] += 1

    hunters_audit = {}
    hunter_origins = Counter()
    for hname, hrow in doc.get("hunters", {}).items():
        hfields = {
            k: dict(value=v, origin="direct_source", source_ref=f"standin:hunters:{hname}.{k}")
            for k, v in hrow.items()
        }
        hunters_audit[hname] = dict(fields=hfields)
        for rec in hfields.values():
            hunter_origins[rec["origin"]] += 1

    required_terrains = ["open", "coast", "islands"]
    maps_audit = {}
    map_origins = Counter()
    for terrain in required_terrains:
        t_groups = [
            g for g in doc.get("groups", [])
            if g.get("terrains") is None or terrain in g["terrains"]
        ]
        terrain_sha = sha256(f"standin:{terrain}".encode("utf8")).hexdigest()
        group_rows = []
        src_file = f"standin_{terrain}.json"
        for idx, g in enumerate(t_groups):
            f_origins = {k: "direct_source" for k in ("species", "count", "distance", "spread")}
            for o in f_origins.values():
                map_origins[o] += 1
            group_rows.append(dict(
                group=deepcopy(g),
                source_ref=f"table:{terrain}:{src_file}#{idx}",
                source_sha256=terrain_sha,
                field_origins=f_origins,
                unmodeled_conditions=[],
            ))
        maps_audit[terrain] = dict(
            terrain=terrain,
            source_kind="table",
            source_name=src_file,
            source_sha256=terrain_sha,
            evidence=f"public-standin-table:{terrain}",
            groups=group_rows,
            notices=[],
        )

    sim_ver = (
        dict(
            available=True,
            ok=True,
            rules_fingerprint=rules_sha,
            wildlife_sha256=wildlife_sha,
            terrains_checked=required_terrains,
        )
        if sim_verification == "default"
        else deepcopy(sim_verification)
    )

    coverage = dict(
        schema=wildlife.COVERAGE_SCHEMA,
        build=build,
        publishable=True,
        version_matched=True,
        calibrated=False,
        training_eligible=False,
        meaning=wildlife.COVERAGE_MEANING,
        source_sha256=source_sha,
        dat_sha256=dat_sha,
        rules_sha256=rules_sha,
        supplement_rules_sha256=rules_sha,
        supplement_rules_binding=dict(
            status="matched",
            matched=True,
            supplement_rules_sha256=rules_sha,
            target_rules_sha256=rules_sha,
        ),
        bindings_sha256=bindings_sha,
        supplement_sha256=supplement_sha,
        opening_sha256=opening_sha,
        wildlife_sha256=wildlife_sha,
        required_terrains=required_terrains,
        missing_terrains=[],
        species=species_audit,
        hunters=hunters_audit,
        harvest_checks={},
        maps=maps_audit,
        blockers=[],
        notices=[],
        sim_verification=sim_ver,
    )

    total_groups = sum(len(m["groups"]) for m in maps_audit.values())
    sim_v_sum = sim_ver or {}
    summary = dict(
        schema=wildlife.SUMMARY_SCHEMA,
        build=build,
        publishable=True,
        version_matched=True,
        rules_binding_status="matched",
        calibrated=False,
        training_eligible=False,
        meaning=wildlife.COVERAGE_MEANING,
        source_sha256=source_sha,
        dat_sha256=dat_sha,
        rules_sha256=rules_sha,
        supplement_sha256=supplement_sha,
        opening_sha256=opening_sha,
        wildlife_sha256=wildlife_sha,
        coverage_sha256=digest(coverage),
        species_counts=dict(
            total=len(species_audit),
            canonical=len(species_audit) - aliases,
            aliases=aliases,
            by_behavior=dict(sorted(by_behavior.items())),
        ),
        field_origins={k: origin_counts[k] for k in wildlife.ORIGINS},
        hunter_origins={k: hunter_origins[k] for k in wildlife.ORIGINS},
        map_origins={k: map_origins[k] for k in wildlife.ORIGINS},
        map_summary=dict(
            required_terrains=len(required_terrains),
            covered_terrains=len(required_terrains),
            missing_terrains=0,
            rms_sources=0,
            table_sources=len(required_terrains),
            total_groups=total_groups,
            unmodeled_condition_entries=0,
            non_uniform_weight_groups=0,
            scaled_groups=0,
            resolved_include_files=0,
        ),
        blocker_count=0,
        blocker_counts={},
        notice_counts={},
        sim_verification=dict(
            available=bool(sim_v_sum.get("available", False)),
            ok=bool(sim_v_sum.get("ok", False)),
            terrains_checked=len(sim_v_sum.get("terrains_checked", ())),
        ),
    )

    payload = {
        "wildlife.json": _encode_release_json(doc),
        "wildlife.coverage.json": _encode_release_json(coverage),
        "wildlife.summary.json": _encode_release_json(summary),
    }
    release = dict(
        schema=wildlife.RELEASE_SCHEMA,
        build=build,
        calibrated=False,
        training_eligible=False,
        rules_sha256=rules_sha,
        source_sha256=source_sha,
        dat_sha256=dat_sha,
        wildlife_sha256=wildlife_sha,
        files={k: sha256(v).hexdigest() for k, v in sorted(payload.items())},
    )
    payload[wildlife.MANIFEST] = _encode_release_json(release)
    for name, raw in payload.items():
        (folder / name).write_bytes(raw)

    pin = converted.pin_for_release(
        folder,
        rules_obj,
        opening_book=actual_opening_book,
        relative_path=rel_sub,
        label=doc["label"],
    )
    return folder, pin


@contextmanager
def pinned(wildlife_pin=None, *, opening_book=None):
    """Temporarily pin the five public documents in this test process alone.

    Pass ``wildlife_pin`` (a ``WildlifePin`` or ``{rules_sha256: WildlifePin}``) to pin a
    public stand-in wildlife release in-process only. ``opening_book`` selects the
    expected public base opening independently of the wildlife release and files on disk.
    """
    pins = {}
    if isinstance(wildlife_pin, converted.WildlifePin):
        pins = {wildlife_pin.rules_sha256: wildlife_pin}
    elif isinstance(wildlife_pin, dict):
        pins = dict(wildlife_pin)
    opening_sha = digest(BOOK if opening_book is None else opening_book)
    row = converted.ProfilePin(converted.DEFAULT_BUILD, RULES.fingerprint, opening_sha,
                               digest(SYSTEMS), digest(INDEX), digest(CIVS), "live-v1", TITLE)
    with (patch.multiple(converted, LIVE=RULES.fingerprint, BOOK=opening_sha,
                         WEAPONS=digest(SYSTEMS), INDEX=digest(INDEX), CIVS=digest(CIVS),
                         PROFILE_PINS=converted._registry(row)),
          patch.dict(converted.TITLES, {RULES.fingerprint: TITLE}),
          patch.dict(converted.WILDLIFE_DIGESTS, pins, clear=False)):
        yield


def profiles(*, wildlife_path=None):
    """In-process pairs. Use them only inside pinned()."""
    return {
        "match": converted.Converted(RULES, BOOK, Path("stand-in"), Path("stand-in"), wildlife_path=wildlife_path),
        "arena": converted.Converted(RULES, SYSTEMS, Path("stand-in"), Path("stand-in")),
    }


if __name__ == "__main__":
    import sys

    print(NOTICE, file=sys.stderr, flush=True)
    with pinned():
        # Import after pinning: battle and server copy these digests at import time.
        from sim.studio.__main__ import main
        main()
