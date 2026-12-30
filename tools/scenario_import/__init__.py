"""Read-only importer for explicitly authorized DE 1.46 single scenarios."""
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

import tools.scenario_ir as ir

from ._binary import ImportLimits, ScenarioImportError, read_source as _read_source
from ._de146 import decode as _decode
from ._metadata import Evidence as _Evidence, SourceDetails

__all__ = ("ImportLimits", "ImportResult", "ReadGrant", "ScenarioImportError", "SourceDetails",
           "import_scenario")

_PARSER = "scenario_import.de146"
_VERSION = "1.0"
_TRANSFORM = "de146.west_xy_rad_to_deg.v1"


@dataclass(frozen=True, slots=True)
class ReadGrant:
    """Out-of-band host decision for one exact source, separate from content rights."""
    allow_read: bool
    source_digest: str
    evidence_id: str


@dataclass(frozen=True, slots=True)
class ImportResult:
    spec: ir.ScenarioSpec
    manifest: ir.SourceManifest
    header: ir.ArtifactHeader
    report: ir.CompatibilityReport
    decision: ir.SourceDecision
    details: SourceDetails


def _check_grant(access, source_kind, rights, authorization, context_id):
    if (type(access) is not ReadGrant or access.allow_read is not True
            or type(access.source_digest) is not str
            or not re.fullmatch("[0-9a-f]{64}", access.source_digest)
            or type(access.evidence_id) is not str
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", access.evidence_id)
            or type(rights) is not ir.RightsClaim or rights.evidence_id != access.evidence_id
            or rights.basis not in ("project_original", "author_permission", "open_license",
                                    "separate_authorization")
            or source_kind not in ("synthetic", "user_authored", "authorized_community",
                                   "authorized_commercial")
            or any(type(v) is not bool for v in (rights.local_simulation, rights.redistribution,
                                                 rights.training))):
        raise ScenarioImportError("READ_DENIED")
    if not callable(authorization):
        _check_authorization(access, authorization)
    if type(context_id) is not str or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", context_id):
        raise ScenarioImportError("CONTEXT")


def _check_authorization(access, grant):
    if (type(grant) is not ir.ImportAuthorization or grant.evidence_id != access.evidence_id
            or grant.source_digest != access.source_digest
            or type(grant.scenario_digest) is not str
            or not re.fullmatch("[0-9a-f]{64}", grant.scenario_digest)
            or any(type(v) is not bool for v in (grant.local_simulation, grant.redistribution,
                                                 grant.training))):
        raise ScenarioImportError("AUTHORIZATION")


def import_scenario(
    path: str | Path, *, access: ReadGrant, source_kind: str, rights: ir.RightsClaim,
    authorization: ir.ImportAuthorization | Callable[[ir.SourceManifest], ir.ImportAuthorization],
    context_id: str, limits: ImportLimits = ImportLimits(),
) -> ImportResult:
    """Check read permission before touching path, then verify both identities.

    For a first import the trusted host may supply a decision function. It receives
    only the candidate manifest. It must verify its own evidence and expected input.
    """
    _check_grant(access, source_kind, rights, authorization, context_id)
    if type(limits) is not ImportLimits:
        raise TypeError("expected ImportLimits")
    data = _read_source(path, limits.max_bytes)
    observed = sha256(data).hexdigest()
    if observed != access.source_digest:
        raise ScenarioImportError("SOURCE_MISMATCH")
    evidence = _Evidence()
    try:
        spec, details = _decode(data, observed, limits, evidence)
    except ir.ScenarioValidationError as exc:
        raise ScenarioImportError(exc.report.issues[0].code, exc.report) from None
    digest = ir.scenario_digest(spec)
    manifest = ir.SourceManifest(ir.SOURCE_SCHEMA, source_kind, "aoe2scenario", "1.46",
                                 observed, digest, _PARSER, _VERSION, "unmapped", _TRANSFORM, rights)
    manifest_id = ir.manifest_digest(manifest)
    grant = authorization(manifest) if callable(authorization) else authorization
    _check_authorization(access, grant)
    decision = ir.assess_source(spec, manifest, observed_source_digest=observed, authorization=grant)
    if any(not reason.startswith("CONFLICT_") for reason in decision.reasons):
        raise ScenarioImportError("IDENTITY_MISMATCH")
    header = ir.ArtifactHeader(ir.ARTIFACT_SCHEMA, "parser", digest, manifest_id, _PARSER,
                               _VERSION, ir.SCHEMA, context_id)
    # Structural conversion only. Runtime, mapping and opening checks belong to consumers.
    static_blocked = any("static_import" in i.scopes and i.status == "BLOCKED" for i in evidence.issues)
    checks = (ir.CompatibilityCheck("parser", "static_import", "BLOCKED" if static_blocked else "SUPPORTED"),)
    report = ir.CompatibilityReport(ir.REPORT_SCHEMA, digest, manifest_id, context_id,
                                    checks, tuple(evidence.issues))
    return ImportResult(spec, manifest, header, report, decision, details)
