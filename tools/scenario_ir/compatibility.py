"""Conservative evidence aggregation. No positive evidence is inferred from silence."""
from dataclasses import dataclass
from types import MappingProxyType

from .codec import scenario_digest
from .contracts import check_binding, same_input
from .schema import Record, ScenarioCompatibilityError
from .validation import require_valid

REPORT_SCHEMA = "sim.scenario_compatibility.v1"
SCOPES = ("static_import", "playable_initial", "dynamic_story")
STATUSES = ("NOT_CHECKED", "SUPPORTED", "APPROXIMATED", "UNSUPPORTED", "BLOCKED")
_STATIC = ("ir", "parser", "terrain", "entities", "runtime")
REQUIRED = MappingProxyType(dict(zip(SCOPES, (_STATIC, _STATIC + ("opening",),
                                              _STATIC + ("opening", "story")))))


def _check(component, scope, status):
    if component not in REQUIRED["dynamic_story"] or scope not in SCOPES or status not in STATUSES:
        raise ScenarioCompatibilityError("invalid component, scope or compatibility status")


@dataclass(frozen=True, slots=True, order=True)
class CompatibilityCheck(Record):
    component: str
    scope: str
    status: str

    def __post_init__(self):
        Record.__post_init__(self)
        _check(self.component, self.scope, self.status)


@dataclass(frozen=True, slots=True, order=True)
class CompatibilityIssue(Record):
    component: str
    code: str
    path: str
    status: str
    scopes: tuple[str, ...]
    message: str

    def __post_init__(self):
        Record.__post_init__(self)
        if type(self.scopes) is not tuple or not self.scopes or self.status == "SUPPORTED":
            raise ScenarioCompatibilityError("expected problem with affected scopes")
        if (type(self.code) is not str or not self.code or type(self.message) is not str
                or type(self.path) is not str or (self.path and not self.path.startswith("/"))):
            raise ScenarioCompatibilityError("invalid issue")
        for scope in self.scopes:
            _check(self.component, scope, self.status)
        object.__setattr__(self, "scopes", tuple(s for s in SCOPES if s in self.scopes))


@dataclass(frozen=True, slots=True)
class CompatibilityReport(Record):
    schema: str
    scenario_digest: str
    manifest_digest: str | None
    context_id: str
    checks: tuple[CompatibilityCheck, ...]
    issues: tuple[CompatibilityIssue, ...]

    def __post_init__(self):
        Record.__post_init__(self)
        if self.schema != REPORT_SCHEMA:
            raise ScenarioCompatibilityError("unsupported report schema")
        check_binding(self.scenario_digest, self.manifest_digest, self.context_id)
        for key, cls in (("checks", CompatibilityCheck), ("issues", CompatibilityIssue)):
            entries = getattr(self, key)
            if type(entries) is not tuple or any(type(e) is not cls for e in entries):
                raise ScenarioCompatibilityError("invalid report entries")
            object.__setattr__(self, key, tuple(sorted(set(entries))))

    @property
    def training_eligible(self):
        return False

    def missing_checks(self, scope):
        if scope not in SCOPES:
            raise ScenarioCompatibilityError("invalid scope")
        checked = {c.component for c in self.checks if c.scope == scope and c.status != "NOT_CHECKED"}
        return tuple(component for component in REQUIRED[scope] if component not in checked)

    def status_for(self, scope):
        missing = self.missing_checks(scope)
        statuses = {c.status for c in self.checks if c.scope == scope}
        statuses.update(i.status for i in self.issues if scope in i.scopes)
        if missing:
            statuses.add("NOT_CHECKED")
        return next(s for s in ("BLOCKED", "UNSUPPORTED", "NOT_CHECKED", "APPROXIMATED", "SUPPORTED")
                    if s in statuses)

    def blocked_for(self, scope):
        return self.status_for(scope) not in ("SUPPORTED", "APPROXIMATED")

    def is_fully_supported(self, scope):
        return self.status_for(scope) == "SUPPORTED"


def merge_reports(first, *others):
    reports = (first, *others)
    if any(type(r) is not CompatibilityReport for r in reports):
        raise ScenarioCompatibilityError("expected compatibility reports")
    same_input(reports, ("scenario_digest", "manifest_digest", "context_id"))
    return CompatibilityReport(REPORT_SCHEMA, first.scenario_digest, first.manifest_digest,
                               first.context_id, tuple(c for r in reports for c in r.checks),
                               tuple(i for r in reports for i in r.issues))


def assess_ir(spec, *, manifest_digest=None, context_id):
    """Certify structure only. Open checks are separate from structural failures."""
    spec = require_valid(spec)
    issues = []

    def note(code, path, scopes, message, status="NOT_CHECKED"):
        issues.append(CompatibilityIssue("ir", code, path, status, scopes, message))

    for i, obj in enumerate(spec.entities):
        if obj.category == "unclassified" or obj.construction == "unknown":
            note("ENTITY_MAPPING_REQUIRED", f"/entities/{i}", SCOPES, "Resolve object type or state")
    for i, r in enumerate(spec.resources):
        if r.blocks and (r.kind != "wood" or r.medium != "land" or r.creation != "standalone"):
            note("RESOURCE_MAPPING_REQUIRED", f"/resources/{i}", SCOPES, "Check obstacle semantics")
    if spec.settings.victory in ("source_other", "unknown"):
        note("VICTORY_UNKNOWN", "/settings/victory", SCOPES[1:], "Check source victory")
    s = spec.story
    if s:
        if s.affects_initial_state != "no" and s.program_state != "available":
            note("OPENING_NOT_VERIFIED", "/story", SCOPES[1:], "Verify opening effects")
        if s.program_state != "available":
            status = "UNSUPPORTED" if s.program_state in ("partial", "unsupported") else "NOT_CHECKED"
            note("PROGRAM_INCOMPLETE", "/story/program_state", SCOPES[2:], "Verify program", status)
        if s.has_xs and not s.dependency_digest:
            note("XS_DEPENDENCY_UNKNOWN", "/story/dependency_digest",
                 SCOPES[2:] if s.affects_initial_state == "no" else SCOPES[1:], "Check dependencies")
    return CompatibilityReport(REPORT_SCHEMA, scenario_digest(spec), manifest_digest, context_id,
                               tuple(CompatibilityCheck("ir", scope, "SUPPORTED") for scope in SCOPES),
                               tuple(issues))
