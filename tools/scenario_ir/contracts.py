"""Bindings for four independent consumers of the same canonical scenario."""
from dataclasses import dataclass

from ._structure import DIGEST, IDENTIFIER
from .schema import SCHEMA, Record, ScenarioCompatibilityError

ARTIFACT_SCHEMA = "sim.scenario_artifact.v1"


def check_binding(scenario_digest, manifest_digest, context_id):
    for d in ((scenario_digest,) if manifest_digest is None else (scenario_digest, manifest_digest)):
        if type(d) is not str or not DIGEST.fullmatch(d):
            raise ScenarioCompatibilityError("invalid digest")
    if type(context_id) is not str or not IDENTIFIER.fullmatch(context_id):
        raise ScenarioCompatibilityError("invalid context_id")


def same_input(entries, keys):
    if not entries:
        raise ScenarioCompatibilityError("empty input", "IR_INPUT_MISMATCH")
    for field in keys:
        if any(getattr(x, field) != getattr(entries[0], field) for x in entries[1:]):
            raise ScenarioCompatibilityError(f"different {field}", "IR_INPUT_MISMATCH")


@dataclass(frozen=True, slots=True)
class ArtifactHeader(Record):
    schema: str
    component: str
    scenario_digest: str
    manifest_digest: str | None
    producer_id: str
    producer_version: str
    contract_version: str
    context_id: str

    def __post_init__(self):
        Record.__post_init__(self)
        check_binding(self.scenario_digest, self.manifest_digest, self.context_id)
        if self.schema != ARTIFACT_SCHEMA or self.component not in ("parser", "terrain", "entities", "story"):
            raise ScenarioCompatibilityError("invalid artifact schema or component")
        if type(self.producer_id) is not str or not IDENTIFIER.fullmatch(self.producer_id):
            raise ScenarioCompatibilityError("invalid producer_id")
        for value in (self.producer_version, self.contract_version):
            if type(value) is not str or not value.strip():
                raise ScenarioCompatibilityError("missing version")


def require_same_input(*headers):
    if any(type(h) is not ArtifactHeader for h in headers):
        raise ScenarioCompatibilityError("expected artifact headers")
    same_input(headers, ("scenario_digest", "manifest_digest", "contract_version", "context_id"))
    if headers[0].contract_version != SCHEMA:
        raise ScenarioCompatibilityError("unsupported contract_version", "IR_INPUT_MISMATCH")
