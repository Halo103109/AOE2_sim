"""Public scenario IR v1 interface. No runtime or game dependencies."""
from .schema import (SCHEMA, Point, Bounds, EntityRef, AreaRef, Digest,
                     ScenarioIRError, ScenarioReferenceError, ScenarioCompatibilityError,
                     ScenarioSpec, ScenarioIdentity, ScenarioSettings, MapSpec, TypeRef,
                     PlayerSpec, ResourceStock, EntitySpec, ResourceSpec, RelationSpec,
                     AreaSpec, OrderTarget, InitialOrderSpec, StoryDescriptor)
from .limits import IRLimits, DEFAULT_LIMITS
from ._structure import ValidationIssue, ValidationReport, ScenarioValidationError
from .validation import validate, require_valid
from .codec import loads, dumps, from_dict, to_dict, scenario_digest, content_digest
from .references import ScenarioIndex, build_index
from .provenance import (SOURCE_SCHEMA, RightsClaim, SourceManifest, ImportAuthorization,
                         SourceDecision, assess_source, manifest_from_dict, manifest_to_dict,
                         manifest_digest)
from .contracts import ARTIFACT_SCHEMA, ArtifactHeader, require_same_input
from .compatibility import (REPORT_SCHEMA, SCOPES, STATUSES, REQUIRED, CompatibilityIssue,
                            CompatibilityCheck, CompatibilityReport, assess_ir, merge_reports)
