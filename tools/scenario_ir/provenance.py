"""Host-supplied permissions and untrusted claims remain distinct."""
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from ._structure import DIGEST, IDENTIFIER, ScenarioValidationError, canonical, plain
from .codec import scenario_digest
from .limits import DEFAULT_LIMITS
from .schema import Record, ScenarioIRError
from .validation import inspect_record

SOURCE_SCHEMA = "sim.scenario_source.v1"


@dataclass(frozen=True, slots=True)
class RightsClaim(Record):
    basis: Literal["project_original", "author_permission", "open_license", "separate_authorization", "unknown"]
    evidence_id: str | None
    local_simulation: bool
    redistribution: bool
    training: bool


@dataclass(frozen=True, slots=True)
class SourceManifest(Record):
    schema: str
    source_kind: Literal["synthetic", "user_authored", "authorized_community",
                         "authorized_commercial", "unknown"]
    source_format: str
    source_version: str
    source_digest: str
    scenario_digest: str
    parser_id: str
    parser_version: str
    mapping_version: str
    coordinate_transform_id: str
    rights: RightsClaim


@dataclass(frozen=True, slots=True)
class ImportAuthorization(Record):
    evidence_id: str
    source_digest: str
    scenario_digest: str
    local_simulation: bool
    redistribution: bool
    training: bool


@dataclass(frozen=True, slots=True)
class SourceDecision(Record):
    local_simulation: bool
    redistribution: bool
    content_training_permission: bool
    reasons: tuple[str, ...]

    @property
    def training_eligible(self):
        return False


def _validate(r, m):
    if m.schema != SOURCE_SCHEMA:
        r.add("/schema", "unsupported schema", "IR_SCHEMA_UNSUPPORTED")
    for key in ("source_digest", "scenario_digest"):
        if not DIGEST.fullmatch(getattr(m, key)):
            r.add("/"+key, "invalid digest")
    for key in ("source_format", "parser_id", "coordinate_transform_id"):
        if not IDENTIFIER.fullmatch(getattr(m, key)):
            r.add("/"+key, "invalid identifier")
    for key in ("source_version", "parser_version", "mapping_version"):
        if not getattr(m, key).strip():
            r.add("/"+key, "empty version")
    if m.rights.evidence_id is not None and not IDENTIFIER.fullmatch(m.rights.evidence_id):
        r.add("/rights/evidence_id", "invalid evidence ID")


def _manifest(data):
    m, report = inspect_record(SourceManifest, data, DEFAULT_LIMITS, _validate)
    if not report.ok:
        raise ScenarioValidationError(report)
    return m


def manifest_from_dict(data):
    if type(data) is not dict:
        raise ScenarioIRError("expected a manifest dictionary")
    return _manifest(data)


def manifest_to_dict(manifest):
    return plain(_manifest(manifest))


def manifest_digest(manifest):
    return sha256(canonical(manifest_to_dict(manifest))).hexdigest()


def assess_source(spec, manifest, *, observed_source_digest, authorization):
    m = _manifest(manifest)
    rights = m.rights
    reasons = []
    if m.source_kind == "unknown" or rights.basis == "unknown":
        reasons.append("UNKNOWN_SOURCE")
    if type(observed_source_digest) is not str or observed_source_digest != m.source_digest:
        reasons.append("SOURCE_MISMATCH")
    if scenario_digest(spec) != m.scenario_digest:
        reasons.append("SCENARIO_MISMATCH")
    if type(authorization) is not ImportAuthorization:
        reasons.append("MISSING_AUTHORIZATION")
    else:
        a = authorization
        if not rights.evidence_id or rights.evidence_id != a.evidence_id:
            reasons.append("EVIDENCE_MISMATCH")
        if a.source_digest != m.source_digest or a.scenario_digest != m.scenario_digest:
            reasons.append("AUTHORIZATION_MISMATCH")
        if any(type(getattr(a, k)) is not bool for k in ("local_simulation", "redistribution", "training")):
            reasons.append("INVALID_AUTHORIZATION")
    if reasons:
        return SourceDecision(False, False, False, tuple(reasons))
    granted = []
    for key in ("local_simulation", "redistribution", "training"):
        claim, host = getattr(rights, key), getattr(authorization, key)
        granted.append(claim and host)
        if claim != host:
            reasons.append("CONFLICT_" + key.upper())
    return SourceDecision(*granted, tuple(reasons))
