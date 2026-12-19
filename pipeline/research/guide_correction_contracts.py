"""Exact authorization for one linked entry or selection correction.

A request may authorize reconsideration, never the desired answer or publication.
The caller supplies a snapshot derived from verified parent inputs. This module
checks that authorization against those inputs without clients, ledgers or writes.
The Stage 4 importer remains responsible for source delivery, owning-model and
provider qualification before constructing that snapshot.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self, TypeGuard

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from pipeline.research.guide_correction_output import TargetedAuthoringPolicyV2
from pipeline.research.runtime import canonical_bytes, digest

if TYPE_CHECKING:
    from pipeline.research.guide_owner_inputs import (
        VerifiedGuideReviewInputs,
        VerifiedProtectedAuthoringInputs,
    )
    from pipeline.research.stage import ResearchConfiguration

from pipeline.research.guide_question_dependencies import RosterQuestionRelevanceScope

SHA256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Owner = Literal["entries", "selection"]
RequiredOwner = Literal["entries", "selection", "basis", "planning", "prose"]
CorrectionKind = Literal["missing_entry", "source_universe_growth", "rank_coverage_reconciliation", "story_group_reconciliation"]
InputRole = Literal[
    "reconciled_research", "boundary", "source_reader", "capture_view", "registry",
    "source_actions", "source_deliveries", "original_evidence", "candidate_inventory",
    "entries", "questions", "page", "child_metadata", "quest_universe", "story_decisions",
    "maps", "provider_proof", "offers", "selection", "selection_proposal", "cast",
    "cast_proposal", "pending_rank", "rank_decision", "plan_proposal", "prepared_plan",
    "author_draft", "prepared_draft", "review",
]
MutationField = Literal[
    "entries", "member_quest_keys", "joins", "omissions", "map_resolutions", "evidence_ids",
    "gaps", "questions", "coverage", "provisional_obligations", "group_semantics", "pair_decisions", "research_notes",
    "roster_relevance", "cast_obligations", "cast", "publication_metadata",
]
Check = Literal[
    "owner_validation", "source_qualification", "map_qualification", "selection_finalization",
    "plan_finalization", "draft_preservation", "link_compilation", "source_review",
    "distinct_view_reader_reviews", "cast_validation", "publication_scope",
]
RecordKey = tuple[str, str]


class CorrectionContractProblem(ValueError):
    """Stable stop code, optionally identifying the real unsupported owner."""

    def __init__(self, code: str, *, required_owner: RequiredOwner | None = None) -> None:
        super().__init__(code)
        self.code, self.required_owner = code, required_owner


class CorrectionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    @field_validator("publication_approval", mode="before", check_fields=False)
    @classmethod
    def no_publication_approval(cls, value: Any) -> bool:
        if type(value) is not bool or value is not False:
            raise ValueError("Correction adjudication is not publication approval")
        return value


class GuideArtifactBinding(CorrectionModel):
    schema_version: Literal["guide_artifact_binding.v1"] = "guide_artifact_binding.v1"
    root_id: Text
    path: Text
    raw_sha256: SHA256
    canonical_payload_sha256: SHA256 | None
    json_member: Text | None = None

    @field_validator("path")
    @classmethod
    def confined_relative_path(cls, value: str) -> str:
        if ("\\" in value or ":" in value or PurePosixPath(value).is_absolute()
                or PureWindowsPath(value).is_absolute() or any(ord(c) < 32 for c in value)
                or any(part in {"", ".", ".."} for part in value.split("/"))):
            raise ValueError("Artifact path must be a normalized relative POSIX path")
        return value

    @model_validator(mode="after")
    def payload_domain(self) -> Self:
        if self.json_member is not None and self.canonical_payload_sha256 is None:
            raise ValueError("A selected JSON member requires its canonical payload hash")
        return self


@dataclass(frozen=True)
class VerifiedGuideArtifact:
    binding: GuideArtifactBinding
    value: Any
    raw_size: int


def verify_artifact_binding(binding: GuideArtifactBinding, roots: Mapping[str, Path]) -> VerifiedGuideArtifact:
    """Read exact confined bytes; canonical payload hashes never replace raw hashes."""
    from pipeline.research.archive_read_context import (
        archive_identity_path,
        archive_read_bytes,
        validate_archive_root_alias,
    )

    binding = GuideArtifactBinding.model_validate_json(canonical_bytes(binding.model_dump(mode="json")))
    if binding.root_id not in roots:
        raise CorrectionContractProblem("correction_artifact_root_unselected")
    root = archive_identity_path(Path(roots[binding.root_id]))
    validate_archive_root_alias(binding.root_id, root)
    path = archive_identity_path(root / binding.path)
    if not path.is_relative_to(root) or path == root:
        raise CorrectionContractProblem("correction_artifact_path_escape")
    try:
        raw = archive_read_bytes(path)
    except OSError as exc:
        raise CorrectionContractProblem("correction_artifact_missing") from exc
    if sha256(raw).hexdigest() != binding.raw_sha256:
        raise CorrectionContractProblem("correction_artifact_raw_hash_mismatch")
    value = None
    if binding.canonical_payload_sha256 is not None:
        try:
            value = json.loads(raw)
            if binding.json_member is not None:
                value = value[binding.json_member]
        except (ValueError, KeyError, TypeError) as exc:
            raise CorrectionContractProblem("correction_artifact_payload_unavailable") from exc
        if digest(value) != binding.canonical_payload_sha256:
            raise CorrectionContractProblem("correction_artifact_payload_hash_mismatch")
    return VerifiedGuideArtifact(binding, value, len(raw))


class GuideCorrectionInputRole(CorrectionModel):
    """Exact selected artifacts, or an explicit absence, for one retained role."""

    role: InputRole
    artifacts: tuple[GuideArtifactBinding, ...] = ()
    absence: Literal["not_yet_created", "not_applicable"] | None = None

    @model_validator(mode="after")
    def explicit_availability(self) -> Self:
        if bool(self.artifacts) == (self.absence is not None):
            raise ValueError("Input role requires artifacts or one explicit absence")
        if len(set(item.model_dump_json() for item in self.artifacts)) != len(self.artifacts):
            raise ValueError("Duplicate input artifact")
        return self


class GuideCorrectionSourceBindings(CorrectionModel):
    schema_version: Literal["guide_correction_source_bindings.v1"] = "guide_correction_source_bindings.v1"
    reader_view_sha256: SHA256
    capture_view_sha256: SHA256
    registry_sha256: SHA256
    delivery_scope_sha256: SHA256


class GuideCorrectionRecordBinding(CorrectionModel):
    """Canonical hash of one host-extracted field under its stable record key."""

    target_key: Text
    field_name: Text
    canonical_sha256: SHA256


class GuideCorrectionMutation(CorrectionModel):
    target_key: Text
    field_name: MutationField


class GuideCorrectionJustification(CorrectionModel):
    schema_version: Literal["guide_correction_justification.v1"] = "guide_correction_justification.v1"
    finding_id: Text
    proposer_id: Text
    kind: Literal["material_finding", "deterministic_functional_gap"]
    required_owner: RequiredOwner
    target_keys: tuple[Text, ...] = Field(min_length=1)
    severity: Literal["material", "optional"]
    support: Literal["supported", "unsupported", "uncertain"]
    original_evidence_ids: tuple[Text, ...]
    original_artifacts: tuple[GuideArtifactBinding, ...] = Field(min_length=1)
    explanation: Text


class GuideCorrectionAdjudication(CorrectionModel):
    schema_version: Literal["guide_correction_adjudication.v1"] = "guide_correction_adjudication.v1"
    adjudication_id: Text
    adjudicator_id: Text
    adjudicator_kind: Literal["agent", "editor"]
    purpose: Literal["correction_scope_only"] = "correction_scope_only"
    publication_approval: Literal[False] = False
    justification_sha256: SHA256
    parent_manifest_raw_sha256: SHA256
    page_id: Text
    page_sha256: SHA256 | None
    source_bindings_sha256: SHA256
    required_owner: RequiredOwner
    target_keys: tuple[Text, ...] = Field(min_length=1)
    verdict: Literal["uphold_material", "reject", "optional", "insufficient_evidence"]
    original_evidence_ids: tuple[Text, ...]
    reason: Text


class GuideCorrectionExecutionProfile(CorrectionModel):
    """Desired child execution identity; qualification remains the service's job."""

    model: Text
    reasoning_effort: Literal["low", "medium", "high", "xhigh", "max", "ultra"]
    request_timeout_seconds: Annotated[int, Field(gt=0)]
    counter_sha256: SHA256
    code_sha256: SHA256
    prompts_sha256: SHA256
    schemas_sha256: SHA256


class GuideCorrectionExecution(CorrectionModel):
    schema_version: Literal["guide_correction_execution.v1"] = "guide_correction_execution.v1"
    child_run_id: Text
    output_path: Text
    campaign_id: Text
    campaign_max_calls: Annotated[int, Field(gt=0)]
    campaign_max_tokens: Annotated[int, Field(gt=0)]
    configuration: dict[str, Any]
    profile: GuideCorrectionExecutionProfile
    absolute_deadline_unix: Annotated[float, Field(gt=0, allow_inf_nan=False)]

    @model_validator(mode="after")
    def complete_configuration(self) -> Self:
        from pipeline.research.stage import ResearchConfiguration

        config = ResearchConfiguration.from_record(self.configuration)
        if (not re.fullmatch(r"research-codex-[A-Za-z0-9_.-]+", self.child_run_id)
                or not re.fullmatch(r"[A-Za-z0-9_.-]+", self.campaign_id)):
            raise ValueError("Explicit native child and campaign identities are required")
        if not Path(self.output_path).is_absolute():
            raise ValueError("Child output must be an explicit absolute path")
        if (config.codex_run_max_calls > self.campaign_max_calls
                or config.codex_run_max_tokens > self.campaign_max_tokens):
            raise ValueError("Child allocation cannot exceed the existing campaign limits")
        return self


AssessmentRole = Literal["entry_source_questions", "story_source_gaps", "selection_questions"]


class GuideQuestionVersion(CorrectionModel):
    key: Text
    assessment_role: AssessmentRole
    question_sha256: SHA256


class GuideQuestionAssessmentSet(CorrectionModel):
    role: AssessmentRole
    artifacts: tuple[GuideArtifactBinding, ...] = Field(min_length=1)
    collection_sha256: SHA256
    questions: tuple[GuideQuestionVersion, ...]

    @model_validator(mode="after")
    def exact_role_and_keys(self) -> Self:
        if (len({q.key for q in self.questions}) != len(self.questions)
                or any(q.assessment_role != self.role for q in self.questions)):
            raise ValueError("Question assessments require unique keys and one exact role")
        return self


class GuideDecisionContext(CorrectionModel):
    """Exact saved owner state; linked assessments do not replace its baseline."""

    schema_version: Literal["guide_decision_context.v1"] = "guide_decision_context.v1"
    owner: Owner
    page_id: Text
    depiction_key: Text
    parent_manifest: GuideArtifactBinding
    assessment_sets: tuple[GuideQuestionAssessmentSet, ...]
    owner_question_versions: tuple[GuideQuestionVersion, ...]
    owner_records_sha256: SHA256
    sources: GuideCorrectionSourceBindings

    @model_validator(mode="after")
    def unique_assessments(self) -> Self:
        if (len({s.role for s in self.assessment_sets}) != len(self.assessment_sets)
                or len({q.key for q in self.owner_question_versions}) != len(self.owner_question_versions)):
            raise ValueError("Decision context requires unique assessment roles and owner keys")
        versions = {(q.assessment_role, q.key, q.question_sha256)
                    for s in self.assessment_sets for q in s.questions}
        if any((q.assessment_role, q.key, q.question_sha256) not in versions
               for q in self.owner_question_versions):
            raise ValueError("Owner question version is outside its bound assessment")
        return self


class GuideCorrectionRequest(CorrectionModel):
    schema_version: Literal["guide_correction_request.v1"] = "guide_correction_request.v1"
    parent_run_id: Text
    parent_manifest: GuideArtifactBinding
    correction_root_run_id: Text
    root_manifest: GuideArtifactBinding
    correction_ordinal: Literal[1] = 1
    page_id: Text
    depiction_key: Text
    parent_page_sha256: SHA256 | None
    owner: Owner
    kind: CorrectionKind
    affected_keys: tuple[Text, ...] = Field(min_length=1)
    allowed_mutations: tuple[GuideCorrectionMutation, ...] = Field(min_length=1)
    preserved_records: tuple[GuideCorrectionRecordBinding, ...] = Field(min_length=1)
    question_revisions: dict[Text, SHA256]
    inputs: tuple[GuideCorrectionInputRole, ...] = Field(min_length=1)
    sources: GuideCorrectionSourceBindings
    justification: GuideCorrectionJustification
    justification_artifact: GuideArtifactBinding
    adjudication: GuideCorrectionAdjudication
    adjudication_artifact: GuideArtifactBinding
    required_checks: tuple[Check, ...] = Field(min_length=1)
    execution: GuideCorrectionExecution

    @field_validator("correction_ordinal", mode="before")
    @classmethod
    def single_transaction(cls, value: Any) -> int:
        if type(value) is not int or value != 1:
            raise ValueError("Only one explicit correction transaction is supported")
        return value

    @model_validator(mode="after")
    def unambiguous_scope(self) -> Self:
        sequences = (self.affected_keys, self.required_checks,
                     tuple(item.role for item in self.inputs),
                     tuple((item.target_key, item.field_name) for item in self.allowed_mutations),
                     tuple((item.target_key, item.field_name) for item in self.preserved_records))
        if any(len(set(items)) != len(items) for items in sequences):
            raise ValueError("Correction scope contains duplicate keys/roles")
        if any(item.target_key not in self.affected_keys for item in self.allowed_mutations):
            raise ValueError("Allowed mutation is outside the exact affected keys")
        mutable = {(item.target_key, item.field_name) for item in self.allowed_mutations}
        if mutable & {(item.target_key, item.field_name) for item in self.preserved_records}:
            raise ValueError("A record field cannot be both mutable and preserved")
        if self.execution.child_run_id in {self.parent_run_id, self.correction_root_run_id}:
            raise ValueError("A correction requires a new linked child identity")
        return self


class GuideCorrectionRequestV2(GuideCorrectionRequest):
    schema_version: Literal["guide_correction_request.v2"] = "guide_correction_request.v2"  # type: ignore[assignment]
    decision_context: GuideDecisionContext

    @model_validator(mode="after")
    def exact_decision_owner(self) -> Self:
        context = self.decision_context
        if ((context.owner, context.page_id, context.depiction_key, context.parent_manifest, context.sources)
                != (self.owner, self.page_id, self.depiction_key, self.parent_manifest, self.sources)
                or self.question_revisions != {q.key: q.question_sha256 for q in context.owner_question_versions}):
            raise ValueError("Correction request does not bind its exact decision context")
        return self


class GuideFailedAuthoringCandidateV1(CorrectionModel):
    """An explicitly selected old native action, never a newest-file search."""

    schema_version: Literal["guide_failed_authoring_candidate.v1"] = "guide_failed_authoring_candidate.v1"
    phase: GuideArtifactBinding
    operation_id: Text
    candidate_payload_sha256: SHA256

    @model_validator(mode="after")
    def whole_native_phase(self) -> Self:
        if self.phase.json_member is not None:
            raise ValueError("Failed candidate selection requires a whole native phase")
        return self


class GuideCorrectionRequestV3(GuideCorrectionRequestV2):
    schema_version: Literal["guide_correction_request.v3"] = "guide_correction_request.v3"  # type: ignore[assignment]
    authoring_policy: TargetedAuthoringPolicyV2
    authoring_approval: GuideArtifactBinding
    failed_authoring_candidate: GuideFailedAuthoringCandidateV1 | None = None

    @model_validator(mode="after")
    def exact_authoring_owner(self) -> Self:
        if (self.authoring_policy.owner != self.owner
                or self.authoring_policy.authoring_approval_raw_sha256 != self.authoring_approval.raw_sha256):
            raise ValueError("Targeted policy must bind the request owner and actual approval artifact")
        return self


class GuideReconciledRoutePermission(CorrectionModel):
    """Declared route interpretation rights over one retained observation."""

    group_key: Text
    route_key: Text
    successor_group_key: Text
    successor_route_key: Text
    allow_principal: bool


class GuideLegacyPlanningQuestionLink(CorrectionModel):
    blocker_text: Text
    question_key: Text
    question_sha256: SHA256


class GuideDependentPlanningScope(CorrectionModel):
    """One native planning subreturn admitted with the entry correction.

    This first version changes linked blockers only. New History structure
    requires a later explicit contract rather than inferred prose authority.
    """

    parent_proposal_sha256: SHA256
    allowed_paths: tuple[Literal["/unresolved_questions"], ...] = Field(min_length=1)
    question_links: tuple[GuideLegacyPlanningQuestionLink, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_exact_links(self) -> Self:
        if (len(set(self.allowed_paths)) != len(self.allowed_paths)
                or len({row.blocker_text for row in self.question_links}) != len(self.question_links)):
            raise ValueError("Dependent planning requires distinct paths and exact legacy blocker links")
        return self


class GuideCorrectionRequestV4(GuideCorrectionRequestV3):
    """Retained-source regrouping with explicitly permitted principal changes."""

    schema_version: Literal["guide_correction_request.v4"] = "guide_correction_request.v4"  # type: ignore[assignment]
    authoring_policy: TargetedAuthoringPolicyV2 | None  # type: ignore[assignment]
    authoring_approval: GuideArtifactBinding | None  # type: ignore[assignment]
    composition_return: Literal["preserve_legacy_targeted", "ordinary_quality_recomposition"]
    route_permissions: tuple[GuideReconciledRoutePermission, ...] = Field(min_length=1)
    dependent_planning: GuideDependentPlanningScope | None

    @model_validator(mode="after")
    def exact_authoring_owner(self) -> Self:
        if self.composition_return == "ordinary_quality_recomposition":
            if (self.parent_page_sha256 is None or self.authoring_policy is not None or self.authoring_approval is None
                    or self.dependent_planning is not None or self.failed_authoring_candidate is not None):
                raise ValueError("Quality recomposition requires an existing composed manuscript and explicit plan approval, without legacy targeted planning rights")
        elif self.parent_page_sha256 is None:
            if (self.authoring_policy is not None or self.authoring_approval is not None
                    or self.dependent_planning is not None or self.failed_authoring_candidate is not None):
                raise ValueError("A pre-manuscript correction has no targeted manuscript or legacy planning rights")
        elif (self.authoring_policy is None or self.authoring_approval is None
                or self.authoring_policy.owner != self.owner
                or self.authoring_policy.authoring_approval_raw_sha256 != self.authoring_approval.raw_sha256):
            raise ValueError("A retained manuscript requires its exact targeted authoring approval")
        return self

    @model_validator(mode="after")
    def explicit_reconciliation_rights(self) -> Self:
        if self.owner != "entries" or self.kind != "story_group_reconciliation":
            raise ValueError("V4 rights require the retained-source entries reconciliation owner")
        identities = [(p.group_key, p.route_key) for p in self.route_permissions]
        successors = [(p.successor_group_key, p.successor_route_key) for p in self.route_permissions]
        if len(set(identities)) != len(identities) or len(set(successors)) != len(successors):
            raise ValueError("Reconciled route rights must be one-to-one")
        return self


class GuidePlanningCorrectionScope(CorrectionModel):
    """Exact prewriting checkpoint; prior proposals are retained history only."""

    public_selection: GuideArtifactBinding
    plan_proposal: GuideArtifactBinding | None
    prepared_plan: GuideArtifactBinding | None
    failed_plan: GuideArtifactBinding | None
    max_plan_turns: Literal[4] = 4

    @model_validator(mode="after")
    def one_checkpoint(self) -> Self:
        if (self.failed_plan is None) == (self.plan_proposal is None):
            raise ValueError("Planning correction requires exactly one failed or accepted plan checkpoint")
        if (self.plan_proposal is None) != (self.prepared_plan is None):
            raise ValueError("An accepted planning checkpoint requires its exact prepared plan")
        return self


class GuidePlanningMutation(CorrectionModel):
    target_key: Text
    field_name: Literal["plan_proposal", "prepared_plan"]


class GuideCorrectionRequestV6(GuideCorrectionRequest):
    """One planning-owned return before any accepted authoring component."""

    schema_version: Literal["guide_correction_request.v6"] = "guide_correction_request.v6"  # type: ignore[assignment]
    owner: Literal["planning"]  # type: ignore[assignment]
    kind: Literal["planning_reconsideration"]  # type: ignore[assignment]
    allowed_mutations: tuple[GuidePlanningMutation, ...] = Field(min_length=1)  # type: ignore[assignment]
    planning_scope: GuidePlanningCorrectionScope

    @model_validator(mode="after")
    def prewriting_only(self) -> Self:
        if self.parent_page_sha256 is not None or set(self.affected_keys) != {self.page_id}:
            raise ValueError("Planning correction is confined to one pre-manuscript page")
        return self


class GuidePublicReassessmentScope(CorrectionModel):
    prior_proposal: GuideArtifactBinding
    prior_assessment: GuideArtifactBinding
    current_context_sha256: SHA256
    materiality_policy_sha256: SHA256
    absolute_deadline_unix: float
    max_check_turns: Literal[1] = 1


class GuidePublicReassessmentMutation(CorrectionModel):
    target_key: Text
    field_name: Literal["public_selection"]


class GuidePublicReassessmentJustification(GuideCorrectionJustification):
    required_owner: Literal["public_selection"]  # type: ignore[assignment]


class GuidePublicReassessmentAdjudication(GuideCorrectionAdjudication):
    required_owner: Literal["public_selection"]  # type: ignore[assignment]


class GuidePublicReassessmentRequestV6(GuideCorrectionRequest):
    """One blind assessment of unchanged public meaning; never another proposal."""

    schema_version: Literal["guide_correction_request.v6"] = "guide_correction_request.v6"  # type: ignore[assignment]
    owner: Literal["public_selection"]  # type: ignore[assignment]
    kind: Literal["public_selection_reassessment"]  # type: ignore[assignment]
    allowed_mutations: tuple[GuidePublicReassessmentMutation, ...] = Field(min_length=1)  # type: ignore[assignment]
    public_reassessment: GuidePublicReassessmentScope
    justification: GuidePublicReassessmentJustification  # type: ignore[assignment]
    adjudication: GuidePublicReassessmentAdjudication  # type: ignore[assignment]

    @model_validator(mode="after")
    def unchanged_prewrite_proposal(self) -> Self:
        if (self.parent_page_sha256 is not None or set(self.affected_keys) != {self.page_id}
                or self.execution.absolute_deadline_unix != self.public_reassessment.absolute_deadline_unix):
            raise ValueError("Public reassessment must retain its prewriting page and original deadline")
        return self



class GuideProseCorrectionScope(CorrectionModel):
    authoring: GuideArtifactBinding
    review: GuideArtifactBinding
    body_fields: tuple[Text, ...] = Field(min_length=1)
    finding_keys: tuple[Text, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def exact_existing_body_fields(self) -> Self:
        if (len(set(self.body_fields)) != len(self.body_fields) or len(set(self.finding_keys)) != len(self.finding_keys)
                or any(not path.startswith(("/history_sections/", "/landmarks/", "/story_invitations/", "/characters/"))
                    for path in self.body_fields)):
            raise ValueError("Prose correction requires unique existing body fields and material findings")
        return self


class GuideProseMutation(CorrectionModel):
    target_key: Text
    field_name: Literal["prose"]


class GuideProseCorrectionRequestV6(GuideCorrectionRequest):
    schema_version: Literal["guide_correction_request.v6"] = "guide_correction_request.v6"  # type: ignore[assignment]
    owner: Literal["prose"]  # type: ignore[assignment]
    kind: Literal["prose_reconsideration"]  # type: ignore[assignment]
    allowed_mutations: tuple[GuideProseMutation, ...] = Field(min_length=1)  # type: ignore[assignment]
    prose_scope: GuideProseCorrectionScope

    @model_validator(mode="after")
    def reviewed_body_only(self) -> Self:
        if self.parent_page_sha256 is None or set(self.affected_keys) != set(self.prose_scope.body_fields):
            raise ValueError("Prose correction must bind its exact reviewed manuscript and body fields")
        return self


class GuideCorrectionRequestV5(GuideCorrectionRequestV2):
    """Prewriting relevance only; the exact unresolved roster facts stay intact."""

    schema_version: Literal["guide_correction_request.v5"] = "guide_correction_request.v5"  # type: ignore[assignment]
    kind: Literal["roster_question_relevance"] = "roster_question_relevance"  # type: ignore[assignment]
    roster_relevance: RosterQuestionRelevanceScope

    @model_validator(mode="after")
    def exact_prewrite_relevance(self) -> Self:
        if self.owner != "entries" or self.parent_page_sha256 is not None:
            raise ValueError("Roster relevance requires a prewriting entry-owner correction")
        if self.roster_relevance.row_key not in self.affected_keys:
            raise ValueError("Roster relevance row is outside its exact admitted scope")
        if self.question_revisions.get(self.roster_relevance.question_key) != self.roster_relevance.question_sha256:
            raise ValueError("Roster relevance must bind its exact current source question")
        return self



class ZoneEntryRequalificationScope(CorrectionModel):
    kind: Literal["zone_entries"]
    prior_candidate_inventory_sha256: SHA256
    prior_quest_universe_sha256: SHA256
    coverage_keys: tuple[Text, ...] = Field(min_length=1)


class CastPublicLinkIntentScope(CorrectionModel):
    kind: Literal["cast_public_link_intent"]
    actor_id: Text
    candidate_sha256: SHA256
    cast_sha256: SHA256
    withheld_wiki_url: Text
    evidence_ids: tuple[Text, ...] = Field(min_length=1)
    prior_cast_gap: Text
    prior_cast_gap_sha256: SHA256


class GuideCorrectionRequestV7(GuideCorrectionRequestV2):
    """Mutually exclusive retained-entry rights, with no new source universe."""

    schema_version: Literal["guide_correction_request.v7"] = "guide_correction_request.v7"  # type: ignore[assignment]
    kind: Literal["entry_requalification"] = "entry_requalification"  # type: ignore[assignment]
    requalification_scope: Annotated[ZoneEntryRequalificationScope | CastPublicLinkIntentScope, Field(discriminator="kind")]

    @model_validator(mode="after")
    def exact_prewriting_scope(self) -> Self:
        if self.owner != "entries" or self.parent_page_sha256 is not None:
            raise ValueError("Retained entry requalification requires prewriting entry ownership")
        scope = self.requalification_scope
        if isinstance(scope, ZoneEntryRequalificationScope):
            if len(set(scope.coverage_keys)) != len(scope.coverage_keys):
                raise ValueError("Zone coverage keys must be exact and distinct")
            fields = {"entries", "map_resolutions", "evidence_ids", "gaps", "questions", "coverage"}
            if not any(row.target_key == self.page_id and row.field_name == "coverage" for row in self.allowed_mutations):
                raise ValueError("Zone requalification must explicitly authorize its final coverage return")
        else:
            if (scope.actor_id not in self.affected_keys or len(set(scope.evidence_ids)) != len(scope.evidence_ids)
                    or digest(scope.prior_cast_gap) != scope.prior_cast_gap_sha256):
                raise ValueError("Cast publication intent lost its exact actor, original proof or conditional gap")
            fields = {"cast", "cast_obligations", "publication_metadata", "gaps"}
        if any(row.field_name not in fields for row in self.allowed_mutations):
            raise ValueError("Entry requalification cannot mix zone and cast publication permissions")
        for row in self.allowed_mutations:
            expected_target = scope.actor_id if isinstance(scope, CastPublicLinkIntentScope) and row.field_name == "publication_metadata" else self.page_id
            if row.field_name in {"coverage", "cast", "cast_obligations", "publication_metadata", "gaps"} and row.target_key != expected_target:
                raise ValueError("Entry requalification mutation has a different exact target")
        return self

class SourceCoverageReturnScope(CorrectionModel):
    """One source owner's exact coverage rows, with retained world and selector work."""

    kind: Literal["source_coverage_return"] = "source_coverage_return"
    entries: GuideArtifactBinding
    prior_inventory_sha256: SHA256
    source_questions_sha256: SHA256
    coverage_revisions: dict[Text, SHA256] = Field(min_length=1)
    source_producers: dict[Text, GuideArtifactBinding] = Field(min_length=1)
    selection_proposal: GuideArtifactBinding
    selection: GuideArtifactBinding
    selector_question_revisions: dict[Text, SHA256]
    qualified_map_proof_sha256: SHA256

    @model_validator(mode="after")
    def exact_source_rows(self) -> Self:
        if set(self.coverage_revisions) != set(self.source_producers):
            raise ValueError("Each source coverage row requires its exact native predecessor")
        return self


class RankWarningDependencyTarget(CorrectionModel):
    body_producer: GuideArtifactBinding
    body_payload_sha256: SHA256
    gap_index: Annotated[int, Field(ge=0)]
    gap_sha256: SHA256
    key: Text
    field_path: Text


class RankWarningDependencyScope(CorrectionModel):
    targets: tuple[RankWarningDependencyTarget, ...] = Field(min_length=1)
    owner_turns: Literal[1] = 1
    independent_turns: Literal[1] = 1

    @model_validator(mode="after")
    def exact_warning_targets(self) -> Self:
        identities = [(row.body_producer.raw_sha256, row.gap_index) for row in self.targets]
        if len(set(identities)) != len(identities) or len({row.key for row in self.targets}) != len(self.targets):
            raise ValueError("Rank warning targets must be distinct and unambiguous")
        return self


class RankCoverageReturnScope(CorrectionModel):
    """Exact approved rank obligations; warning effects need their own typed proof."""

    kind: Literal["rank_coverage_return"] = "rank_coverage_return"
    entries: GuideArtifactBinding
    selection_proposal: GuideArtifactBinding
    selection: GuideArtifactBinding
    rank_decisions: tuple[GuideArtifactBinding, ...] = Field(min_length=1)
    pending_revisions: dict[Text, SHA256] = Field(min_length=1)
    warning_revisions: dict[Text, SHA256]
    prepared_draft: GuideArtifactBinding
    prepared_plan: GuideArtifactBinding
    body: GuideArtifactBinding
    warning_dependencies: RankWarningDependencyScope | None = None


class CaptionReturnFinding(CorrectionModel):
    """Independent feedback about one exact caption, never new source authority."""

    schema_version: Literal["caption_return_finding.v1"] = "caption_return_finding.v1"
    key: Text
    reviewer_id: Text
    caption_result_sha256: SHA256
    field_path: Literal["/at_a_glance/text"] = "/at_a_glance/text"
    severity: Literal["material"] = "material"
    explanation: Text
    original_artifact: GuideArtifactBinding


class CaptionReturnScope(CorrectionModel):
    """Replace the caption while retaining the accepted body and its effective links."""

    kind: Literal["caption_return"] = "caption_return"
    entries: GuideArtifactBinding
    selection_proposal: GuideArtifactBinding
    selection: GuideArtifactBinding
    authoring: GuideArtifactBinding
    prepared_draft: GuideArtifactBinding
    prepared_plan: GuideArtifactBinding
    caption_assignment: GuideArtifactBinding
    prepared_caption: GuideArtifactBinding
    prepared_body: GuideArtifactBinding
    findings: tuple[GuideArtifactBinding, ...] = Field(min_length=1)
    finding_revisions: dict[Text, SHA256] = Field(min_length=1)
    max_caption_turns: Literal[2] = 2


class PublicSelectionPairPermission(CorrectionModel):
    """One explicitly new pair; never a renewal of the inherited allowance."""

    schema_version: Literal["public_selection_pair_permission.v1"] = "public_selection_pair_permission.v1"
    page_id: Text
    scope_core_sha256: SHA256
    inherited_pairs: Literal[0]
    additional_pairs: Literal[1]
    authorizer_id: Text
    reviewer_id: Text
    implementer_id: Text
    reason: Text

    @model_validator(mode="after")
    def independent_permission(self) -> Self:
        if self.reviewer_id == self.implementer_id:
            raise ValueError("The new public-pair permission requires independent review")
        return self


class PublicSelectionReturnScope(CorrectionModel):
    """Correct only rejected public meanings using the same accepted source owners."""

    kind: Literal["public_selection_return"] = "public_selection_return"
    entries: GuideArtifactBinding
    selection_proposal: GuideArtifactBinding
    selection: GuideArtifactBinding
    assignment: GuideArtifactBinding
    assignment_identity_sha256: SHA256
    prior_proposal: GuideArtifactBinding
    prior_assessment: GuideArtifactBinding
    editable_meaning_revisions: dict[Text, SHA256] = Field(min_length=1)
    new_pair_permission: GuideArtifactBinding


class AcceptedComponentCheckpointV1(CorrectionModel):
    """Accepted inputs survive a later attempted owner result; this is not approval."""

    schema_version: Literal["accepted_component_checkpoint.v1"] = "accepted_component_checkpoint.v1"
    page_id: Text
    depiction_key: Text
    owner_state: GuideArtifactBinding
    accepted_parent_manifest: GuideArtifactBinding
    pending_parent_manifest: GuideArtifactBinding
    accepted_content_sha256: SHA256
    source_authority_sha256: SHA256
    assignment_identity_sha256: SHA256
    current_context_sha256: SHA256
    artifact_roots: dict[Text, Text]
    attempt_input_roots: dict[Text, Text] = {}
    pending_request: GuideArtifactBinding | None = None
    pending_authorization: GuideArtifactBinding | None = None
    pending_review: GuideArtifactBinding | None = None
    pending_claim: GuideArtifactBinding | None = None
    pending_claim_sha256: SHA256 | None = None
    producer_frozen_digest: SHA256 | None = None
    request_identity_sha256: SHA256 | None = None
    normalization: Literal["accepted_state", "retained_parent_after_attempt"] = "accepted_state"

    @model_validator(mode="after")
    def normalized_attempt_is_explicit(self) -> Self:
        if self.normalization == "retained_parent_after_attempt" and any(value is None for value in (
                self.pending_request, self.pending_authorization, self.pending_review, self.pending_claim, self.pending_claim_sha256)):
            raise ValueError("Recovered checkpoints require the exact actual attempt and authority")
        return self


class ComponentAttemptRecordV1(CorrectionModel):
    """Actual attempted work is distinct from accepted input and output pointers."""

    schema_version: Literal["component_attempt_record.v1"] = "component_attempt_record.v1"
    page_id: Text
    request: GuideArtifactBinding
    accepted_checkpoint: GuideArtifactBinding
    native_phases: tuple[GuideArtifactBinding, ...]
    native_operation_ids: tuple[Text, ...]
    verdict: Literal["pass", "revise", "blocked"] | None
    state: Literal["accepted", "rejected", "interrupted"]
    accepted_component: GuideArtifactBinding | None
    stop_reason: str | None


class PublicAssessmentOnlyPermission(CorrectionModel):
    schema_version: Literal["public_assessment_only_permission.v1"] = "public_assessment_only_permission.v1"
    page_id: Text
    scope_core_sha256: SHA256
    max_check_turns: Literal[1] = 1
    authorizer_id: Text
    reviewer_id: Text
    implementer_id: Text
    reason: Text

    @model_validator(mode="after")
    def independent_permission(self) -> Self:
        if self.reviewer_id == self.implementer_id:
            raise ValueError("Assessment-only permission requires independent review")
        return self


class PublicAssessmentReturnScope(CorrectionModel):
    """One check of an unchanged proposal, not permission for another proposer."""

    kind: Literal["public_assessment_return"] = "public_assessment_return"
    entries: GuideArtifactBinding
    selection_proposal: GuideArtifactBinding
    selection: GuideArtifactBinding
    assignment: GuideArtifactBinding
    assignment_identity_sha256: SHA256
    prior_proposal: GuideArtifactBinding
    prior_assessment: GuideArtifactBinding
    accepted_checkpoint: GuideArtifactBinding
    assessment_permission: GuideArtifactBinding


class OwnerProseReturnScope(CorrectionModel):
    """Explicit owner-requested edits of existing non-AAG text, never source findings."""

    kind: Literal["owner_prose_return"] = "owner_prose_return"
    entries: GuideArtifactBinding
    selection_proposal: GuideArtifactBinding
    selection: GuideArtifactBinding
    authoring: GuideArtifactBinding
    prepared_draft: GuideArtifactBinding
    prepared_plan: GuideArtifactBinding
    prepared_body: GuideArtifactBinding
    owner_request: GuideArtifactBinding
    body_fields: tuple[Text, ...] = Field(min_length=1)
    max_writer_turns: Literal[2] = 2

    @model_validator(mode="after")
    def exact_text_leaves(self) -> Self:
        if (len(set(self.body_fields)) != len(self.body_fields)
                or any(not value.endswith("/text") or not value.startswith(("/currently/", "/overview/",
                    "/history_sections/", "/landmarks/", "/story_invitations/", "/characters/"))
                    for value in self.body_fields)):
            raise ValueError("Owner prose return requires distinct existing non-caption text leaves")
        return self


class CastRoleReturnScope(CorrectionModel):
    """Reconsider exact opening-role fields without changing cast or manuscript."""

    kind: Literal["cast_role_return"] = "cast_role_return"
    entries: GuideArtifactBinding
    cast_producer: GuideArtifactBinding
    selection_proposal: GuideArtifactBinding
    selection: GuideArtifactBinding
    authoring: GuideArtifactBinding
    prepared_draft: GuideArtifactBinding
    prepared_plan: GuideArtifactBinding
    prepared_body: GuideArtifactBinding
    prior_cast_sha256: SHA256
    actor_role_revisions: dict[Text, SHA256] = Field(min_length=1)
    actor_evidence_ids: dict[Text, tuple[Text, ...]]
    owner_turns: Literal[2] = 2
    independent_turns: Literal[1] = 1

    @model_validator(mode="after")
    def exact_actor_evidence(self) -> Self:
        if (self.actor_role_revisions.keys() != self.actor_evidence_ids.keys()
                or any(not ids or len(set(ids)) != len(ids) for ids in self.actor_evidence_ids.values())):
            raise ValueError("Cast-role return requires positive original evidence for each exact actor")
        return self


class GuideComponentMutation(GuideCorrectionMutation):
    field_name: MutationField | Literal["caption", "public_selection", "prose", "roles"]


class GuideComponentJustification(GuideCorrectionJustification):
    kind: Literal["material_finding", "deterministic_functional_gap", "owner_requested_revision"]
    required_owner: RequiredOwner | Literal["caption", "public_selection"]


class GuideComponentAdjudication(GuideCorrectionAdjudication):
    required_owner: RequiredOwner | Literal["caption", "public_selection"]


class ComponentInheritedDeadline(CorrectionModel):
    kind: Literal["inherited"] = "inherited"
    prior_deadline_unix: Annotated[float, Field(gt=0, allow_inf_nan=False)]


class ComponentDeadlineExtension(CorrectionModel):
    kind: Literal["explicit_extension"] = "explicit_extension"
    prior_deadline_unix: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    new_deadline_unix: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    permission: GuideArtifactBinding


class ComponentDeadlinePermission(CorrectionModel):
    schema_version: Literal["guide_component_deadline_permission.v1"] = "guide_component_deadline_permission.v1"
    authorizer_id: Text
    work_identity_sha256: SHA256
    parent_manifest_raw_sha256: SHA256
    prior_deadline_unix: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    new_deadline_unix: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    reason: Text


class ComponentTechnicalDiagnosis(CorrectionModel):
    schema_version: Literal["guide_component_technical_diagnosis.v1"] = "guide_component_technical_diagnosis.v1"
    implementer_id: Text
    reviewer_id: Text
    disposition: Literal["accepted"] = "accepted"
    failure_kind: Literal["implementation", "native_protocol"]
    prior_claim_raw_sha256: SHA256
    prior_runtime_sha256: SHA256
    previous_code_sha256: SHA256
    reviewed_code_sha256: SHA256
    review_artifacts: tuple[GuideArtifactBinding, ...] = Field(min_length=1)
    reason: Text


class ComponentRetryUnaccepted(CorrectionModel):
    kind: Literal["retry_unaccepted"] = "retry_unaccepted"
    prior_claim_raw_sha256: SHA256
    prior_attempt_manifest: GuideArtifactBinding
    prior_request_sha256: SHA256
    prior_runtime_sha256: SHA256
    diagnosis: GuideArtifactBinding


class ComponentFinishAcceptedSource(ComponentRetryUnaccepted):
    kind: Literal["finish_accepted_native"] = "finish_accepted_native"  # type: ignore[assignment]
    source_phase: GuideArtifactBinding
    native_authority: GuideArtifactBinding


class ComponentRetainedRankPair(CorrectionModel):
    derivation: GuideArtifactBinding
    owner_producer: GuideArtifactBinding
    independent_producer: GuideArtifactBinding


class ComponentFinishAcceptedRank(ComponentRetryUnaccepted):
    kind: Literal["finish_accepted_native"] = "finish_accepted_native"  # type: ignore[assignment]
    rank_pair: ComponentRetainedRankPair
    native_authority: GuideArtifactBinding


class ComponentWorkAuthorization(CorrectionModel):
    """Current permission for new owned work, never a replacement spending history."""

    schema_version: Literal["guide_component_work_authorization.v1"] = "guide_component_work_authorization.v1"
    approval_id: Text
    authorizer_id: Text
    implementer_id: Text
    page_id: Text
    parent_manifest: GuideArtifactBinding
    work_identity_sha256: SHA256
    work_scope_sha256: SHA256
    execution_sha256: SHA256
    allocation_manifest: GuideArtifactBinding
    predecessor_execution_authority: GuideArtifactBinding
    inherited_public_pairs_remaining: Annotated[int, Field(ge=0, le=2)]
    max_public_pairs: Annotated[int, Field(ge=0, le=2)]
    deadline: Annotated[ComponentInheritedDeadline | ComponentDeadlineExtension, Field(discriminator="kind")]
    reason: Text
    transition: ComponentRetryUnaccepted | ComponentFinishAcceptedSource | ComponentFinishAcceptedRank | None = None
    publication_approval: Literal[False] = False


class ComponentWorkReview(CorrectionModel):
    schema_version: Literal["guide_component_work_review.v1"] = "guide_component_work_review.v1"
    reviewer_id: Text
    implementer_id: Text
    authorization_raw_sha256: SHA256
    work_identity_sha256: SHA256
    work_scope_sha256: SHA256
    execution_sha256: SHA256
    verdict: Literal["GO", "NO_GO"]
    findings: tuple[Text, ...]

    @model_validator(mode="after")
    def independent_reviewer(self) -> Self:
        if self.reviewer_id == self.implementer_id:
            raise ValueError("Component work requires an independent reviewer")
        return self


class GuideCorrectionRequestV8(GuideCorrectionRequest):
    """A new explicit component scope over accepted work; old requests stay immutable."""

    schema_version: Literal["guide_correction_request.v8"] = "guide_correction_request.v8"  # type: ignore[assignment]
    kind: Literal["source_coverage_return", "rank_coverage_return", "caption_return", "public_selection_return", "public_assessment_return", "owner_prose_return", "cast_role_return"]  # type: ignore[assignment]
    correction_ordinal: Annotated[int, Field(ge=2)]  # type: ignore[assignment]
    owner: Literal["entries", "selection", "caption", "public_selection", "prose"]  # type: ignore[assignment]
    allowed_mutations: tuple[GuideComponentMutation, ...] = Field(min_length=1)  # type: ignore[assignment]
    justification: GuideComponentJustification
    adjudication: GuideComponentAdjudication
    work_scope: Annotated[SourceCoverageReturnScope | RankCoverageReturnScope | CaptionReturnScope | PublicSelectionReturnScope | PublicAssessmentReturnScope | OwnerProseReturnScope | CastRoleReturnScope, Field(discriminator="kind")]
    work_authorization: GuideArtifactBinding
    work_review: GuideArtifactBinding

    @field_validator("correction_ordinal", mode="before")
    @classmethod
    def single_transaction(cls, value: Any) -> int:
        if type(value) is not int or value < 2:
            raise ValueError("New component work requires its derived position after the original transaction")
        return value

    @model_validator(mode="after")
    def exact_owned_component(self) -> Self:
        if self.work_scope.entries.canonical_payload_sha256 is None or self.work_scope.selection.canonical_payload_sha256 is None:
            raise ValueError("Component identity requires exact qualified payload hashes")
        expected_owner = ("prose" if isinstance(self.work_scope, OwnerProseReturnScope) else
            "entries" if isinstance(self.work_scope, (SourceCoverageReturnScope, CastRoleReturnScope)) else
            "caption" if isinstance(self.work_scope, CaptionReturnScope) else
            "public_selection" if isinstance(self.work_scope, (PublicSelectionReturnScope, PublicAssessmentReturnScope)) else "selection")
        if self.owner != expected_owner or self.kind != self.work_scope.kind:
            raise ValueError("Component kind, owner and typed scope must agree")
        if self.inputs and self.work_scope.entries not in tuple(a for role in self.inputs for a in role.artifacts):
            raise ValueError("Component work must bind its exact accepted entries input")
        expected_targets = set(self.work_scope.actor_role_revisions) if isinstance(self.work_scope, CastRoleReturnScope) else set(self.work_scope.body_fields) if isinstance(self.work_scope, OwnerProseReturnScope) else {self.page_id} if isinstance(self.work_scope, (SourceCoverageReturnScope, CaptionReturnScope, PublicSelectionReturnScope, PublicAssessmentReturnScope)) else {"characters"}
        if set(self.affected_keys) != expected_targets:
            raise ValueError("Component record mutations must name their exact owning record; revisions live in the typed scope")
        if isinstance(self.work_scope, CastRoleReturnScope):
            if (self.parent_page_sha256 is None or {(row.target_key, row.field_name) for row in self.allowed_mutations}
                    != {(actor_id, "roles") for actor_id in self.work_scope.actor_role_revisions}):
                raise ValueError("Cast-role return owns only exact existing character relationships")
        if isinstance(self.work_scope, OwnerProseReturnScope):
            if (self.parent_page_sha256 is None
                    or {(row.target_key, row.field_name) for row in self.allowed_mutations}
                    != {(path, "prose") for path in self.work_scope.body_fields}):
                raise ValueError("Owner prose return can edit only the exact accepted manuscript leaves")
        if isinstance(self.work_scope, RankCoverageReturnScope) and {
                (row.target_key, row.field_name) for row in self.allowed_mutations} != {("characters", "coverage")}:
            raise ValueError("Rank coverage work cannot authorize cast facts or prose changes")
        if isinstance(self.work_scope, SourceCoverageReturnScope) and {
                (row.target_key, row.field_name) for row in self.allowed_mutations} != {(self.page_id, "coverage")}:
            raise ValueError("Source coverage work cannot authorize world or question changes")
        if isinstance(self.work_scope, CaptionReturnScope):
            if self.parent_page_sha256 is None or {(row.target_key, row.field_name) for row in self.allowed_mutations} != {(self.page_id, "caption")}:
                raise ValueError("Caption work owns only its accepted caption component")
            if any(ref.canonical_payload_sha256 is None for ref in (
                    self.work_scope.prepared_caption, self.work_scope.prepared_body, self.work_scope.prepared_draft)):
                raise ValueError("Caption work requires exact accepted component payload hashes")
        if isinstance(self.work_scope, (PublicSelectionReturnScope, PublicAssessmentReturnScope)):
            if any(ref.canonical_payload_sha256 is None for ref in (self.work_scope.entries,
                    self.work_scope.selection_proposal,self.work_scope.selection,self.work_scope.assignment)):
                raise ValueError("Public return requires immutable component and assignment content hashes")
            if self.parent_page_sha256 is not None or {(row.target_key, row.field_name) for row in self.allowed_mutations} != {(self.page_id, "public_selection")}:
                raise ValueError("Public return owns only rejected meanings before writing")
        return self


def component_work_identity(request: GuideCorrectionRequestV8) -> str:
    """Exclude approval and child IDs so siblings cannot spend the same work twice."""
    scope = request.work_scope
    if isinstance(scope, CastRoleReturnScope):
        return digest({"root_manifest": request.root_manifest.raw_sha256, "page_id": request.page_id,
            "kind": request.kind, "cast": scope.prior_cast_sha256,
            "selection": scope.selection.canonical_payload_sha256,
            "roles": scope.actor_role_revisions, "original_evidence": scope.actor_evidence_ids})
    if isinstance(scope, OwnerProseReturnScope):
        return digest({"root_manifest": request.root_manifest.raw_sha256,
            "page_id": request.page_id, "kind": request.kind,
            "authoring": scope.authoring.canonical_payload_sha256,
            "prepared_body": scope.prepared_body.canonical_payload_sha256,
            "owner_request": scope.owner_request.canonical_payload_sha256,
            "body_fields": sorted(scope.body_fields)})
    if isinstance(scope, PublicAssessmentReturnScope):
        return digest({"root_manifest": request.root_manifest.raw_sha256,
            "page_id": request.page_id, "kind": request.kind,
            "entries": scope.entries.canonical_payload_sha256,
            "selection_proposal": scope.selection_proposal.canonical_payload_sha256,
            "selection": scope.selection.canonical_payload_sha256,
            "assignment": scope.assignment_identity_sha256,
            "proposal_producer": scope.prior_proposal.raw_sha256})
    if isinstance(scope, PublicSelectionReturnScope):
        return digest({"page_id": request.page_id, "kind": request.kind,
            "assignment": scope.assignment_identity_sha256,
            "entries": scope.entries.canonical_payload_sha256,
            "selection_proposal": scope.selection_proposal.canonical_payload_sha256,
            "selection": scope.selection.canonical_payload_sha256})
    if isinstance(scope, CaptionReturnScope):
        return digest({"page_id": request.page_id, "kind": request.kind,
            "parent_component_sha256": scope.prepared_caption.canonical_payload_sha256,
            "retained_body_sha256": scope.prepared_body.canonical_payload_sha256,
            "target": "/at_a_glance/text"})
    targets = scope.coverage_revisions if isinstance(scope, SourceCoverageReturnScope) else scope.pending_revisions
    return digest({"page_id": request.page_id, "kind": request.kind,
        "parent_component_sha256": scope.entries.canonical_payload_sha256,
        "selection_sha256": scope.selection.canonical_payload_sha256, "targets": targets})


def supports_decision_context(request: GuideCorrectionRequest) -> TypeGuard[GuideCorrectionRequestV2]:
    """Known context-bearing versions; this grants no targeted authoring rights."""
    return isinstance(request, GuideCorrectionRequestV2) and request.schema_version in {
        "guide_correction_request.v2", "guide_correction_request.v3", "guide_correction_request.v4", "guide_correction_request.v5", "guide_correction_request.v7"}


def parse_correction_request_json(value: str | bytes) -> GuideCorrectionRequest:
    """Read explicit versions without adding fields to historical hash domains."""
    record = json.loads(value)
    schema = record.get("schema_version") if isinstance(record, dict) else None
    if schema == "guide_correction_request.v1":
        return GuideCorrectionRequest.model_validate_json(value)
    if schema == "guide_correction_request.v2":
        return GuideCorrectionRequestV2.model_validate_json(value)
    if schema == "guide_correction_request.v3":
        return GuideCorrectionRequestV3.model_validate_json(value)
    if schema == "guide_correction_request.v4":
        return GuideCorrectionRequestV4.model_validate_json(value)
    if schema == "guide_correction_request.v5":
        return GuideCorrectionRequestV5.model_validate_json(value)
    if schema == "guide_correction_request.v6":
        if record.get("kind") == "prose_reconsideration":
            return GuideProseCorrectionRequestV6.model_validate_json(value)
        model = GuidePublicReassessmentRequestV6 if record.get("kind") == "public_selection_reassessment" else GuideCorrectionRequestV6
        return model.model_validate_json(value)
    if schema == "guide_correction_request.v8":
        return GuideCorrectionRequestV8.model_validate_json(value)
    if schema == "guide_correction_request.v7":
        return GuideCorrectionRequestV7.model_validate_json(value)
    raise CorrectionContractProblem("correction_request_schema_unsupported")


@dataclass(frozen=True)
class GuideCorrectionSnapshot:
    """Host authority produced by the read-only parent-input importer.

    It must describe the full selected source universe and all preserved owner
    fields, not a model-proposed subset or the old adapter's focused packet.
    """

    parent_run_id: str
    parent_manifest: GuideArtifactBinding
    correction_root_run_id: str
    root_manifest: GuideArtifactBinding
    campaign_id: str
    campaign_max_calls: int
    campaign_max_tokens: int
    page_id: str
    depiction_key: str
    page_sha256: str | None
    inputs: tuple[GuideCorrectionInputRole, ...]
    sources: GuideCorrectionSourceBindings
    qualified_evidence_ids: frozenset[str]
    question_revisions: Mapping[str, str]
    record_hashes: Mapping[RecordKey, str]
    required_preserved_records: frozenset[RecordKey]
    decision_context: GuideDecisionContext | None = None
    planning_scope: GuidePlanningCorrectionScope | None = None
    public_reassessment: GuidePublicReassessmentScope | None = None
    prose_scope: GuideProseCorrectionScope | None = None


@dataclass(frozen=True)
class GuideCorrectionAdmission:
    request_sha256: str
    import_specification_sha256: str
    configuration: ResearchConfiguration
    canonical_output_path: Path
    correction_root_run_id: str
    page_id: str
    absolute_deadline_unix: float
    parent_records: tuple[GuideCorrectionRecordBinding, ...]


_COMMON_ROLES = frozenset({
    "reconciled_research", "boundary", "source_reader", "capture_view", "registry",
    "source_actions", "source_deliveries", "original_evidence", "candidate_inventory",
    "entries", "questions", "page", "child_metadata", "selection", "selection_proposal",
    "plan_proposal", "prepared_plan", "author_draft", "prepared_draft", "review",
})
_CORE_PRESENT = frozenset({"reconciled_research", "boundary", "source_reader", "capture_view", "registry",
                           "source_actions", "source_deliveries", "original_evidence", "candidate_inventory", "entries"})
_REVIEW_CHECKS = frozenset({"owner_validation", "source_qualification", "selection_finalization",
    "plan_finalization", "draft_preservation", "link_compilation", "source_review",
    "distinct_view_reader_reviews", "publication_scope"})
_ALLOWED_FIELDS = {
    "source_coverage_return": {"coverage"},
    "rank_coverage_return": {"coverage", "provisional_obligations"},
    "caption_return": {"caption"},
    "public_selection_return": {"public_selection"},
    "public_assessment_return": {"public_selection"},
    "owner_prose_return": {"prose"},
    "cast_role_return": {"roles"},
    "entry_requalification": {"entries", "map_resolutions", "evidence_ids", "gaps", "questions", "coverage", "cast", "cast_obligations", "publication_metadata"},
    "roster_question_relevance": {"roster_relevance", "cast_obligations", "coverage", "gaps"},
    "planning_reconsideration": {"plan_proposal", "prepared_plan"},
    "public_selection_reassessment": {"public_selection"},
    "prose_reconsideration": {"prose"},
    "missing_entry": {"entries", "map_resolutions", "evidence_ids", "gaps", "questions"},
    "source_universe_growth": {"entries", "member_quest_keys", "joins", "omissions", "map_resolutions", "evidence_ids", "gaps", "questions"},
    "rank_coverage_reconciliation": {"coverage", "provisional_obligations"},
    "story_group_reconciliation": {"group_semantics", "entries", "member_quest_keys", "joins", "evidence_ids", "gaps", "questions", "map_resolutions", "pair_decisions", "research_notes"},
}


def _same(actual: Any, expected: Any, code: str) -> None:
    if actual != expected:
        raise CorrectionContractProblem(code)


def validate_targeted_authoring_approval(request: GuideCorrectionRequestV3, *, roots: Mapping[str, Path]) -> None:
    """Bind the actual implementation-approval record, not a policy's claim."""
    binding = request.authoring_approval
    if binding.json_member is not None or binding.canonical_payload_sha256 is None:
        raise CorrectionContractProblem("correction_authoring_approval_whole_json_required")
    if request.authoring_policy is not None:
        _same(binding.raw_sha256, request.authoring_policy.authoring_approval_raw_sha256,
              "correction_authoring_approval_changed")
    record = verify_artifact_binding(binding, roots).value
    if (not isinstance(record, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(record.get("approved_plan_sha256", "")))
            or not isinstance(record.get("user_instruction"), str) or not record["user_instruction"].strip()
            or not isinstance(record.get("interpretation"), str) or not record["interpretation"].strip()):
        raise CorrectionContractProblem("correction_authoring_plan_approval_required")
    # The existing independent exact-request review binds these actual bytes.
    # This record adds no spending pool or content/publication approval.


def _validate_targeted_authoring_scope(request: GuideCorrectionRequestV3, *,
        protected: VerifiedProtectedAuthoringInputs | None) -> None:
    from pipeline.research.guide_owner_inputs import VerifiedProtectedAuthoringInputs

    if not isinstance(protected, VerifiedProtectedAuthoringInputs):
        raise CorrectionContractProblem("correction_targeted_protected_manuscript_required")
    protected.validate(library=protected.owner_inputs.library)
    policy = request.authoring_policy
    _same(policy.owner, request.owner, "correction_targeted_owner_changed")
    _same((protected.recipe.owner.page_id, protected.recipe.owner.depiction_key),
          (request.page_id, request.depiction_key), "correction_targeted_manuscript_subject_changed")
    _same(policy.prior_draft_sha256, digest(protected.raw_draft.model_dump(mode="json")),
          "correction_targeted_draft_changed")
    _same(policy.parent_selection_sha256, digest(protected.selection.model_dump(mode="json")),
          "correction_targeted_parent_selection_changed")
    mutable = {(item.target_key, item.field_name) for item in request.allowed_mutations}
    entry = request.owner == "entries" and request.kind in {"missing_entry", "source_universe_growth", "story_group_reconciliation"}
    rank = request.owner == "selection" and request.kind == "rank_coverage_reconciliation"
    for permission in policy.card_permissions:
        fields = {field for key, field in mutable if key == permission.owner_key}
        if permission.owner_key not in request.affected_keys:
            raise CorrectionContractProblem("correction_targeted_card_owner_outside_scope")
        if entry:
            if permission.collection != "story_invitations" or not fields & {"entries", "map_resolutions"}:
                raise CorrectionContractProblem("correction_targeted_card_mutation_outside_scope")
            if ("updated" in permission.actions and permission.allowed_authored_suffixes
                    and not permission.existing_card_ids):
                raise CorrectionContractProblem("correction_targeted_authored_update_card_ids_required")
        elif rank:
            if (permission.collection != "characters" or not fields & {"coverage", "provisional_obligations"}
                    or permission.actions != ["updated"] or permission.allowed_authored_suffixes or policy.gap_permissions):
                raise CorrectionContractProblem("correction_rank_authoring_must_remain_binding_only")
        else:
            raise CorrectionContractProblem("correction_targeted_owner_unsupported")
        cards = getattr(protected.raw_draft.page, permission.collection, None)
        if cards is None:
            raise CorrectionContractProblem("correction_targeted_collection_not_applicable")
        if set(permission.existing_card_ids) - {card.id for card in cards}:
            raise CorrectionContractProblem("correction_targeted_existing_card_missing")
    gaps = protected.raw_draft.writer_gaps
    for gap_permission in policy.gap_permissions:
        matches = [gap for gap in gaps if gap.key == gap_permission.prior_gap_key]
        if len(matches) != 1 or digest(matches[0].model_dump(mode="json")) != gap_permission.prior_gap_sha256:
            raise CorrectionContractProblem("correction_targeted_old_gap_changed_or_ambiguous")
        if gap_permission.prior_gap_key != gap_permission.question_key:
            raise CorrectionContractProblem("correction_targeted_gap_question_identity_unsupported", required_owner=request.owner)
        if gap_permission.question_key not in request.question_revisions:
            raise CorrectionContractProblem("correction_targeted_gap_question_not_owned")
        if gap_permission.collection not in {card.collection for card in policy.card_permissions}:
            raise CorrectionContractProblem("correction_targeted_gap_collection_outside_scope")


def _first_review_at_qualified_checkpoint(request: GuideCorrectionRequest, role: GuideCorrectionInputRole,
        qualified: Any) -> bool:
    """A checked linked manuscript can precede its first independent review.

    The caller has already rebound/requalified this authority and checkpoint.
    This only recognizes that exact unfinished role; it grants no review result
    and does not relax any other manuscript or preservation requirement.
    """
    from pipeline.research.guide_correction_cycle import (
        AuthorizedContinuationAuthorityV3,
        QualifiedAcceptedEntryCheckpoint,
        QualifiedAuthorizedContinuation,
    )
    from pipeline.research.guide_owner_inputs import VerifiedGuideReviewInputs

    if (not isinstance(qualified, QualifiedAuthorizedContinuation)
            or not isinstance(qualified.authority, AuthorizedContinuationAuthorityV3)
            or role.artifacts or role.absence != "not_yet_created"):
        return False
    checkpoint = qualified.work_checkpoint
    if (not isinstance(checkpoint, QualifiedAcceptedEntryCheckpoint) or checkpoint.next_stage != "review"
            or not isinstance(checkpoint.review_inputs, VerifiedGuideReviewInputs)):
        return False
    return (checkpoint.parent_manifest == request.parent_manifest
        and checkpoint.parent_request.page_id == request.page_id
        and checkpoint.parent_request.depiction_key == request.depiction_key
        and checkpoint.source_bindings == request.sources
        and checkpoint.review_inputs.prepared_draft.page_sha256 == request.parent_page_sha256)


def _protected_manuscript_at_qualified_checkpoint(request: GuideCorrectionRequest,
        roles: Mapping[str, GuideCorrectionInputRole], snapshot: GuideCorrectionSnapshot,
        qualified: Any, protected: VerifiedProtectedAuthoringInputs | None) -> bool:
    """Recognize verified old prose separately from unfinished current authoring."""
    from pipeline.research.guide_correction_cycle import (
        AuthorizedContinuationAuthorityV3,
        QualifiedAcceptedEntryCheckpoint,
        QualifiedAuthorizedContinuation,
    )
    from pipeline.research.guide_owner_inputs import VerifiedProtectedAuthoringInputs

    if (not isinstance(qualified, QualifiedAuthorizedContinuation)
            or not isinstance(qualified.authority, AuthorizedContinuationAuthorityV3)
            or not isinstance(protected, VerifiedProtectedAuthoringInputs)):
        return False
    checkpoint = qualified.work_checkpoint
    if (not isinstance(checkpoint, QualifiedAcceptedEntryCheckpoint)
            or checkpoint.next_stage not in {"entry_scope", "selection", "writing"} or request.owner != "entries"):
        return False
    checkpoint.validate()
    owner = checkpoint.owner_inputs
    if (owner.provenance is None or checkpoint.parent_manifest != request.parent_manifest
            or checkpoint.parent_request.execution.child_run_id != request.parent_run_id
            or checkpoint.source_bindings != request.sources):
        return False
    if checkpoint.next_stage == "writing":
        from pipeline.research.guide_owner_inputs import VerifiedGuidePlanningInputs

        planning = checkpoint.planning_inputs
        if (owner.selection is None or owner.selection_proposal is None
                or not isinstance(planning, VerifiedGuidePlanningInputs)
                or planning.owner_inputs.snapshot_sha256 != owner.snapshot_sha256):
            return False
        writing_absent = ("page", "author_draft", "prepared_draft", "review")
        if any(roles[name].artifacts or roles[name].absence != "not_yet_created" for name in writing_absent):
            return False
        expected = {
            "selection": (owner.provenance.producers.selection, owner.selection),
            "selection_proposal": (owner.provenance.producers.selection_proposal, owner.selection_proposal),
            "plan_proposal": (planning.producer, planning.proposal),
            "prepared_plan": (planning.prepared_plan_binding, planning.plan),
        }
        for name, (producer, model) in expected.items():
            if producer is None or len(roles[name].artifacts) != 1:
                return False
            selected = roles[name].artifacts[0]
            if (selected.root_id, selected.path, selected.raw_sha256) != (producer.root_id, producer.path, producer.raw_sha256):
                return False
            value = verify_artifact_binding(selected, owner.artifact_roots).value
            if selected.json_member is None and isinstance(value, dict) and "payload" in value:
                value = value["payload"]
            if value != model.model_dump(mode="json"):
                return False
    else:
        if owner.selection is not None or owner.selection_proposal is not None:
            return False
        absent = ("page", "selection", "selection_proposal", "author_draft", "prepared_draft", "review")
        if (any(roles[name].artifacts or roles[name].absence != "not_yet_created" for name in absent)
                or any(not roles[name].artifacts for name in ("plan_proposal", "prepared_plan"))):
            return False
    protected.validate(library=owner.library)
    if ((protected.recipe.owner.page_id, protected.recipe.owner.depiction_key)
            != (request.page_id, request.depiction_key)
            or owner.basis.metadata.id != request.page_id
            or protected.prepared_draft.page_sha256 != request.parent_page_sha256):
        return False
    raw_hash = digest(protected.raw_draft.model_dump(mode="json"))
    key = request.page_id, "retained_author_payload"
    preserved = {(row.target_key, row.field_name): row.canonical_sha256 for row in request.preserved_records}
    if preserved.get(key) != raw_hash or snapshot.record_hashes.get(key) != raw_hash:
        return False
    # The current sealed owner must retain this exact old producer closure.
    # A separately valid manuscript cannot supply another checkpoint's lineage.
    recipe = protected.recipe.model_dump(mode="json")
    matching = [ref for ref in owner.provenance.immutable_inputs
        if ref.canonical_payload_sha256 == digest(recipe)
        and verify_artifact_binding(ref, owner.artifact_roots).value == recipe]
    return len(matching) == 1


def _first_review_of_ordinary_parent(request: GuideCorrectionRequest,
        roles: Mapping[str, GuideCorrectionInputRole], snapshot: GuideCorrectionSnapshot,
        parent: Mapping[str, Any], review: VerifiedGuideReviewInputs | None) -> bool:
    """A real ordinary linked manuscript can precede its first completed review.

    The service supplies the existing cold-loader seal. This recognizes only
    the absent review role; all other manuscript and correction checks remain.
    """
    from pipeline.research.guide_owner_inputs import VerifiedGuideReviewInputs
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    missing = roles["review"]
    if (not isinstance(review, VerifiedGuideReviewInputs) or request.owner != "entries"
            or request.kind not in {"missing_entry", "source_universe_growth", "story_group_reconciliation"}
            or "guide_correction_lineage" in parent["frozen"]
            or request.parent_run_id != request.correction_root_run_id
            or request.parent_manifest != request.root_manifest
            or missing.artifacts or missing.absence != "not_yet_created"):
        return False
    owner = review.owner_inputs
    if owner.provenance is None or owner.selection is None or owner.selection_proposal is None:
        return False
    basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=owner.library, offered_evidence_ids=set(owner.authorized_original_ids),
        entries=owner.entries, selection=owner.selection)
    review.validate(basis=basis, selection=owner.selection,
        depiction_key=request.depiction_key, library=owner.library)
    if (owner.provenance.parent_manifest != request.parent_manifest
            or owner.basis.metadata.id != request.page_id
            or owner.provenance.depiction_key != request.depiction_key
            or review.prepared_draft.page_sha256 != request.parent_page_sha256
            or snapshot.sources.reader_view_sha256 != owner.library.view_digest
            or snapshot.sources.capture_view_sha256 != owner.library.source_view_ref
            or snapshot.record_hashes.get((request.page_id, "retained_author_payload"))
                != digest(review.raw_author_payload.model_dump(mode="json"))
            or snapshot.record_hashes.get((request.page_id, "basis_semantics")) != digest({
                "research": owner.basis.research.model_dump(mode="json"),
                "boundary": owner.basis.boundary.model_dump(mode="json")})):
        return False
    recipe = review.protected_authoring.recipe
    expected = {"selection": owner.provenance.producers.selection,
        "selection_proposal": owner.provenance.producers.selection_proposal,
        "plan_proposal": recipe.plan_proposal, "prepared_plan": recipe.prepared_plan,
        "author_draft": recipe.author_draft, "prepared_draft": recipe.prepared_draft, "page": recipe.page}
    # Some roles select a native phase's payload, while its proof recipe retains
    # the whole phase. Both must identify the same exact immutable artifact.
    def identity(ref: GuideArtifactBinding) -> tuple[str, str, str]:
        return ref.root_id, ref.path, ref.raw_sha256

    return all(reference is not None and identity(reference) in {
        identity(actual) for actual in roles[name].artifacts} for name, reference in expected.items())


def protected_uses_composition(protected: Any) -> bool:
    """Read the actual producer; a recipe version does not identify its writer.

    V2 protected recipes also wrap historical whole-draft model calls. Only an
    authenticated host-composition producer needs the new recomposition route.
    """
    if protected is None or getattr(protected.recipe, "schema_version", None) != "guide_protected_authoring.v2":
        return False
    from pipeline.research.guide_authoring_artifacts import (
        GuideAuthoringArtifactsV1,
        HostCompositionProducerV1,
        HostCompositionProducerWeb,
        read_model,
    )

    value = read_model(protected.recipe.authoring_output, protected.owner_inputs.artifact_roots,
        GuideAuthoringArtifactsV1)
    return isinstance(value.producer, (HostCompositionProducerV1, HostCompositionProducerWeb))


def validate_correction_request(
    request: GuideCorrectionRequest, *, roots: Mapping[str, Path], snapshot: GuideCorrectionSnapshot,
    now_unix: float, authorized_continuation: Any = None,
    protected_authoring: VerifiedProtectedAuthoringInputs | None = None,
    ordinary_review_inputs: VerifiedGuideReviewInputs | None = None,
    component_work: Any = None,
) -> GuideCorrectionAdmission:
    """Check exact provenance and scope before any native setup or durable claim."""
    from pipeline.research.archive_read_context import require_live_archive_access
    from pipeline.research.stage import ResearchConfiguration

    require_live_archive_access()
    request = parse_correction_request_json(canonical_bytes(request.model_dump(mode="json")))
    if isinstance(request, GuideCorrectionRequestV8):
        from dataclasses import replace

        from pipeline.research.guide_correction_cycle import QualifiedComponentWork

        if (not isinstance(component_work, QualifiedComponentWork)
                or component_work.request_sha256 != digest(request.model_dump(mode="json"))
                or dict(component_work.artifact_roots) != dict(roots) or authorized_continuation is not None):
            raise CorrectionContractProblem("component_work_qualified_intake_required")
        snapshot = replace(snapshot, correction_root_run_id=request.correction_root_run_id, root_manifest=request.root_manifest)
    elif component_work is not None:
        raise CorrectionContractProblem("component_work_requires_v8_request")
    if authorized_continuation is not None:
        from pipeline.research.guide_correction_cycle import bind_authorized_continuation_snapshot

        snapshot = bind_authorized_continuation_snapshot(snapshot, authorized_continuation,
            request=request, now_unix=now_unix)
    _same((request.parent_run_id, request.parent_manifest, request.correction_root_run_id, request.root_manifest,
           request.page_id, request.depiction_key, request.parent_page_sha256),
          (snapshot.parent_run_id, snapshot.parent_manifest, snapshot.correction_root_run_id, snapshot.root_manifest,
           snapshot.page_id, snapshot.depiction_key, snapshot.page_sha256), "correction_parent_binding_stale")
    parent = verify_artifact_binding(request.parent_manifest, roots).value
    root = verify_artifact_binding(request.root_manifest, roots).value
    for manifest, run_id in ((parent, request.parent_run_id), (root, request.correction_root_run_id)):
        if (not isinstance(manifest, dict) or manifest.get("schema_version") != "research_run.v1"
                or not isinstance(manifest.get("frozen"), dict)
                or manifest.get("frozen_digest") != digest(manifest["frozen"])
                or manifest["frozen"].get("run_id") != run_id):
            raise CorrectionContractProblem("correction_manifest_identity_invalid")
    # Historical saved-data ancestry is not a prior correction transaction.
    # The selected historical run becomes the root; a caller cannot replace it.
    if "guide_correction_lineage" not in parent["frozen"]:
        _same((request.correction_root_run_id, request.root_manifest),
              (request.parent_run_id, request.parent_manifest), "correction_root_not_parent")
    elif authorized_continuation is None and component_work is None:
        raise CorrectionContractProblem("correction_root_page_transaction_consumed")
    _same((request.execution.campaign_id, request.execution.campaign_max_calls, request.execution.campaign_max_tokens),
          (snapshot.campaign_id, snapshot.campaign_max_calls, snapshot.campaign_max_tokens),
          "correction_campaign_binding_changed")
    _same(parent["frozen"].get("campaign_id"), snapshot.campaign_id, "correction_parent_campaign_mismatch")
    _same(request.inputs, snapshot.inputs, "correction_input_roles_stale")
    _same(request.sources, snapshot.sources, "correction_source_bindings_stale")
    if supports_decision_context(request):
        _same(request.decision_context, snapshot.decision_context, "correction_decision_context_stale")
    _same(request.question_revisions, dict(snapshot.question_revisions), "correction_question_revision_stale")
    roles: dict[str, GuideCorrectionInputRole] = {item.role: item for item in request.inputs}
    planning = isinstance(request, GuideCorrectionRequestV6)
    reassessment = isinstance(request, GuidePublicReassessmentRequestV6)
    owner_prose = isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, OwnerProseReturnScope)
    cast_role = isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, CastRoleReturnScope)
    prose = isinstance(request, GuideProseCorrectionRequestV6) or owner_prose
    caption = isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, CaptionReturnScope)
    public_return = isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, (PublicSelectionReturnScope, PublicAssessmentReturnScope))
    if planning:
        _same(request.planning_scope, snapshot.planning_scope, "correction_planning_checkpoint_stale")
    if reassessment:
        _same(request.public_reassessment, snapshot.public_reassessment, "correction_public_reassessment_stale")
    if prose and not owner_prose:
        _same(request.prose_scope, snapshot.prose_scope, "correction_prose_checkpoint_stale")
    if caption:
        if protected_authoring is None or not protected_uses_composition(protected_authoring):
            raise CorrectionContractProblem("caption_return_requires_exact_composed_parent")
        protected_authoring.validate(library=protected_authoring.owner_inputs.library)
        recipe = protected_authoring.recipe
        _same((request.work_scope.authoring, request.work_scope.prepared_draft, request.work_scope.prepared_plan),
            (recipe.authoring_output, recipe.prepared_draft, recipe.prepared_plan), "caption_return_protected_components_changed")
        if not roles["review"].artifacts and roles["review"].absence != "not_yet_created":
            raise CorrectionContractProblem("caption_return_review_absence_not_explicit")
    needed = _COMMON_ROLES
    if not planning and not reassessment and not prose and not caption and not public_return:
        needed = needed | ({"cast", "cast_proposal", "pending_rank", "rank_decision"}
            if request.kind in {"rank_coverage_reconciliation", "rank_coverage_return", "roster_question_relevance"}
            or (isinstance(request, GuideCorrectionRequestV7) and isinstance(request.requalification_scope, CastPublicLinkIntentScope)) else {"quest_universe", "story_decisions", "maps", "provider_proof", "offers"})
    if not needed.issubset(roles):
        raise CorrectionContractProblem("correction_required_input_role_missing")
    if any(not roles[role].artifacts for role in _CORE_PRESENT):
        raise CorrectionContractProblem("correction_required_provenance_absent")
    if request.parent_page_sha256 is None:
        if roles["page"].absence != "not_yet_created":
            raise CorrectionContractProblem("correction_missing_page_not_explicit")
    elif ((not roles["page"].artifacts or any(not roles[role].artifacts for role in (
            "selection", "selection_proposal", "plan_proposal", "prepared_plan", "author_draft", "prepared_draft"))
            or (not roles["review"].artifacts
                and not _first_review_at_qualified_checkpoint(request, roles["review"], authorized_continuation)
                and not _first_review_of_ordinary_parent(request, roles, snapshot, parent, ordinary_review_inputs)
                and not caption))
            and not _protected_manuscript_at_qualified_checkpoint(request, roles, snapshot,
                authorized_continuation, protected_authoring)):
        raise CorrectionContractProblem("correction_retained_manuscript_lineage_missing")
    if request.kind in {"rank_coverage_reconciliation", "rank_coverage_return"}:
        if request.owner != "selection":
            raise CorrectionContractProblem("correction_mixed_ownership", required_owner="selection")
        if request.parent_page_sha256 is None or any(not roles[role].artifacts for role in ("cast", "cast_proposal", "pending_rank", "rank_decision")):
            raise CorrectionContractProblem("correction_rank_lineage_missing")
        if not request.question_revisions:
            raise CorrectionContractProblem("correction_rank_question_binding_missing")
    elif not planning and not reassessment and not prose and not caption and not public_return and request.owner != "entries":
        raise CorrectionContractProblem("correction_mixed_ownership", required_owner="entries")
    if request.kind == "source_universe_growth" and any(not roles[role].artifacts for role in ("quest_universe", "story_decisions")):
        raise CorrectionContractProblem("correction_full_source_universe_missing")
    if request.question_revisions and not roles["questions"].artifacts:
        raise CorrectionContractProblem("correction_question_artifact_missing")
    justification, adjudication = request.justification, request.adjudication
    for required_owner in (justification.required_owner, adjudication.required_owner):
        if required_owner not in ({"planning"} if planning else {"public_selection"} if reassessment else {"prose"} if prose else {"caption"} if caption else {"public_selection"} if public_return else {"entries", "selection"}):
            raise CorrectionContractProblem("unsupported_return_owner", required_owner=required_owner)
        if required_owner != request.owner:
            raise CorrectionContractProblem("correction_mixed_ownership", required_owner=required_owner)
    owner_requested_optional = owner_prose or (cast_role and justification.kind == "owner_requested_revision")
    if owner_requested_optional:
        if justification.kind != "owner_requested_revision" or justification.severity != "optional" or justification.support != "supported":
            raise CorrectionContractProblem("owner_revision_requires_explicit_supported_request")
    elif justification.severity != "material" or justification.support != "supported":
        raise CorrectionContractProblem("correction_justification_not_material_supported")
    if adjudication.verdict != ("optional" if owner_requested_optional else "uphold_material") or adjudication.adjudicator_id == justification.proposer_id:
        raise CorrectionContractProblem("correction_independent_adjudication_required")
    _same(set(justification.target_keys), set(request.affected_keys), "correction_justification_target_mismatch")
    _same(set(adjudication.target_keys), set(request.affected_keys), "correction_adjudication_target_mismatch")
    _same((adjudication.justification_sha256, adjudication.parent_manifest_raw_sha256, adjudication.page_id,
           adjudication.page_sha256, adjudication.source_bindings_sha256),
          (digest(justification.model_dump(mode="json")), request.parent_manifest.raw_sha256, request.page_id, request.parent_page_sha256,
           digest(request.sources.model_dump(mode="json"))), "correction_adjudication_stale")
    if justification.kind == "material_finding" and (not justification.original_evidence_ids or not adjudication.original_evidence_ids):
        raise CorrectionContractProblem("correction_original_evidence_required")
    if (set(justification.original_evidence_ids) | set(adjudication.original_evidence_ids)) - snapshot.qualified_evidence_ids:
        raise CorrectionContractProblem("correction_evidence_not_qualified")
    all_bindings = [binding for role in request.inputs for binding in role.artifacts]
    if isinstance(request, GuideCorrectionRequestV8):
        all_bindings.extend((request.work_authorization, request.work_review))
        if public_return:
            scope = request.work_scope
            all_bindings.extend((scope.assignment, scope.prior_proposal, scope.prior_assessment))
            all_bindings.extend((scope.accepted_checkpoint, scope.assessment_permission) if isinstance(scope, PublicAssessmentReturnScope) else (scope.new_pair_permission,))
        if cast_role:
            scope = request.work_scope
            all_bindings.extend((scope.cast_producer, scope.authoring, scope.prepared_draft, scope.prepared_plan, scope.prepared_body))
        if owner_prose:
            scope = request.work_scope
            all_bindings.extend((scope.authoring, scope.prepared_draft, scope.prepared_plan, scope.prepared_body, scope.owner_request))
        if caption:
            scope = request.work_scope
            all_bindings.extend((scope.authoring, scope.prepared_draft, scope.prepared_plan, scope.caption_assignment,
                scope.prepared_caption, scope.prepared_body, *scope.findings))
        if isinstance(request.work_scope, SourceCoverageReturnScope) and (request.parent_page_sha256 is not None
                or any(roles[name].artifacts for name in ("plan_proposal", "prepared_plan", "author_draft", "prepared_draft"))):
            raise CorrectionContractProblem("component_source_coverage_requires_preplanning_parent")
    if planning:
        all_bindings.extend(binding for binding in (
            request.planning_scope.public_selection, request.planning_scope.plan_proposal,
            request.planning_scope.prepared_plan, request.planning_scope.failed_plan) if binding is not None)
    if reassessment:
        all_bindings.extend((request.public_reassessment.prior_proposal, request.public_reassessment.prior_assessment))
    if prose and not owner_prose:
        all_bindings.extend((request.prose_scope.authoring, request.prose_scope.review))
    for binding in (*all_bindings, *justification.original_artifacts):
        verify_artifact_binding(binding, roots)
    selected = {binding.model_dump_json() for binding in all_bindings}
    if any(binding.model_dump_json() not in selected for binding in justification.original_artifacts):
        raise CorrectionContractProblem("correction_justification_provenance_unselected")
    for binding, record in ((request.justification_artifact, justification), (request.adjudication_artifact, adjudication)):
        _same(verify_artifact_binding(binding, roots).value, record.model_dump(mode="json"), "correction_authorization_artifact_mismatch")
    if any(item.field_name not in _ALLOWED_FIELDS[request.kind] for item in request.allowed_mutations):
        raise CorrectionContractProblem("correction_mutation_outside_owner_scope")
    preserved = {(item.target_key, item.field_name): item.canonical_sha256 for item in request.preserved_records}
    mutable_fields = {(item.target_key, item.field_name) for item in request.allowed_mutations}
    released = ({(key, "roles") for key in request.work_scope.actor_role_revisions} if cast_role else {(path, "prose") for path in request.work_scope.body_fields} if owner_prose else {(request.page_id, "coverage")} if isinstance(request.work_scope, SourceCoverageReturnScope)
        else {(request.page_id, "caption")} if caption else {(request.page_id, "public_selection")} if public_return else {("characters", "coverage")}) if isinstance(request, GuideCorrectionRequestV8) else set()
    if request.kind == "story_group_reconciliation":
        from pipeline.research.guide_story_reconciliation import validate_reconciliation_admission

        released = validate_reconciliation_admission(request, snapshot, roots)
    if isinstance(request, GuideCorrectionRequestV7):
        scope = request.requalification_scope
        if isinstance(scope, ZoneEntryRequalificationScope):
            expected = {"candidate_inventory": scope.prior_candidate_inventory_sha256,
                        "quest_universe": scope.prior_quest_universe_sha256}
        else:
            expected = {"cast": scope.cast_sha256}
            # The typed publication-intent runner checks the exact marker-only
            # delta; no general cast fact or actor-selection rights are released.
            released.add((request.page_id, "cast"))
        # Completed-owner continuations retain the original mutation scope. Its
        # preconditions were checked against the checkpoint's historical input,
        # while these role bindings deliberately name the accepted current state.
        checkpoint = getattr(authorized_continuation, "work_checkpoint", None)
        if checkpoint is not None:
            from pipeline.research.guide_correction_cycle import (
                QualifiedAcceptedEntryCheckpoint,
                validate_checkpoint_advance_scope,
            )

            if not isinstance(checkpoint, QualifiedAcceptedEntryCheckpoint) or checkpoint.next_stage == "entry_scope":
                raise CorrectionContractProblem("correction_requalification_requires_completed_owner")
            validate_checkpoint_advance_scope(checkpoint.parent_request, request, checkpoint)
        for role_name, expected_digest in (() if checkpoint is not None else expected.items()):
            if len(roles[role_name].artifacts) != 1 or roles[role_name].artifacts[0].canonical_payload_sha256 != expected_digest:
                raise CorrectionContractProblem("correction_requalification_predecessor_changed")
    required_preserved = (snapshot.required_preserved_records - released) | (snapshot.record_hashes.keys() - mutable_fields)
    if not required_preserved.issubset(preserved):
        raise CorrectionContractProblem("correction_preservation_scope_incomplete")
    if any(snapshot.record_hashes.get(key) != value for key, value in preserved.items()):
        raise CorrectionContractProblem("correction_preserved_record_stale")
    if isinstance(request, GuideCorrectionRequestV3) and request.authoring_policy is not None:
        validate_targeted_authoring_approval(request, roots=roots)
        if request.failed_authoring_candidate is not None:
            verify_artifact_binding(request.failed_authoring_candidate.phase, roots)
        _validate_targeted_authoring_scope(request, protected=protected_authoring)
    composed_parent = protected_uses_composition(protected_authoring)
    if isinstance(request, GuideCorrectionRequestV4) and request.composition_return == "ordinary_quality_recomposition":
        if (parent["frozen"].get("guide_quality_policy") != "guide_quality.v1" or protected_authoring is None
                or not composed_parent):
            raise CorrectionContractProblem("correction_quality_recomposition_requires_its_composed_parent")
        protected_authoring.validate(library=protected_authoring.owner_inputs.library)
        validate_targeted_authoring_approval(request, roots=roots)
    elif composed_parent and not prose and not caption and not public_return and not cast_role and not (isinstance(request, GuideCorrectionRequestV8) and isinstance(request.work_scope, RankCoverageReturnScope)):
        raise CorrectionContractProblem("correction_composed_parent_requires_explicit_quality_recomposition")
    if caption and (not composed_parent or protected_authoring is None):
        raise CorrectionContractProblem("caption_return_requires_exact_composed_parent")
    checks = set(request.required_checks)
    if not _REVIEW_CHECKS.issubset(checks) or (request.owner == "entries" and "map_qualification" not in checks):
        raise CorrectionContractProblem("correction_downstream_check_missing")
    if (request.kind in {"rank_coverage_reconciliation", "rank_coverage_return", "cast_role_return"}
            or caption and (request.page_id, "cast") in snapshot.record_hashes) and "cast_validation" not in checks:
        raise CorrectionContractProblem("correction_downstream_check_missing")
    config = ResearchConfiguration.from_record(request.execution.configuration)
    remaining = request.execution.absolute_deadline_unix - now_unix
    if not 0 < remaining <= config.deadline_seconds:
        raise CorrectionContractProblem("correction_child_deadline_invalid")
    output = Path(request.execution.output_path).resolve()
    if output.name != request.execution.child_run_id or any(
            output.is_relative_to(Path(path).resolve()) or Path(path).resolve().is_relative_to(output)
            for path in roots.values()):
        raise CorrectionContractProblem("correction_child_output_overlaps_inputs")
    parent_records = tuple(GuideCorrectionRecordBinding(target_key=key[0], field_name=key[1], canonical_sha256=value)
                           for key, value in sorted(snapshot.record_hashes.items()))
    import_specification = {"inputs": [item.model_dump(mode="json") for item in request.inputs],
        "sources": request.sources.model_dump(mode="json"),
        "parent": request.parent_manifest.model_dump(mode="json"), "root": request.root_manifest.model_dump(mode="json"),
        "parent_records": [item.model_dump(mode="json") for item in parent_records]}
    if isinstance(request, GuideCorrectionRequestV8):
        import_specification["work_scope"] = request.work_scope.model_dump(mode="json")
    if supports_decision_context(request):
        import_specification["decision_context"] = request.decision_context.model_dump(mode="json")
    if planning:
        import_specification["planning_scope"] = request.planning_scope.model_dump(mode="json")
    if reassessment:
        import_specification["public_reassessment"] = request.public_reassessment.model_dump(mode="json")
    if prose and not owner_prose:
        import_specification["prose_scope"] = request.prose_scope.model_dump(mode="json")
    return GuideCorrectionAdmission(digest(request.model_dump(mode="json")), digest(import_specification), config, output,
        request.correction_root_run_id, request.page_id, request.execution.absolute_deadline_unix, parent_records)


class GuideCorrectionChange(CorrectionModel):
    target_key: Text
    field_name: MutationField
    before_sha256: SHA256 | None
    after_sha256: SHA256 | None


class GuideCorrectionCheckResult(CorrectionModel):
    check: Check
    status: Literal["passed", "failed", "stopped", "missing"]
    artifact: GuideArtifactBinding | None

    @model_validator(mode="after")
    def checked_has_receipt(self) -> Self:
        if self.status in {"passed", "failed"} and self.artifact is None:
            raise ValueError("A completed check requires its exact result artifact")
        return self


class GuideDecisionSuccessor(CorrectionModel):
    schema_version: Literal["guide_decision_successor.v1"] = "guide_decision_successor.v1"
    request_sha256: SHA256
    import_specification_sha256: SHA256
    parent_run_id: Text
    correction_root_run_id: Text
    child_run_id: Text
    page_id: Text
    owner: Owner
    kind: CorrectionKind | Literal["roster_question_relevance", "entry_requalification"]
    owner_decision: Literal["accepted", "rejected", "blocked"]
    selected_result: Literal["parent", "successor"]
    changes: tuple[GuideCorrectionChange, ...]
    preserved_records: tuple[GuideCorrectionRecordBinding, ...]
    source_additions: tuple[GuideArtifactBinding, ...]
    reuse_receipts: tuple[GuideArtifactBinding, ...]
    output_artifacts: tuple[GuideArtifactBinding, ...]
    checks: tuple[GuideCorrectionCheckResult, ...]
    prose_changed: bool
    binding_only_revalidation: bool
    publication_approval: Literal[False] = False

    @model_validator(mode="after")
    def honest_disposition(self) -> Self:
        if self.owner_decision != "accepted" and self.selected_result != "parent":
            raise ValueError("An unsuccessful owner decision leaves the parent selected")
        owner_check = next((item for item in self.checks if item.check == "owner_validation"), None)
        if self.owner_decision == "accepted" and (owner_check is None or owner_check.status != "passed"):
            raise ValueError("An accepted owner decision requires passed owner validation")
        if self.binding_only_revalidation and self.prose_changed:
            raise ValueError("Binding-only revalidation cannot change prose")
        if len({item.check for item in self.checks}) != len(self.checks):
            raise ValueError("Duplicate successor check")
        if len({(item.target_key, item.field_name) for item in self.changes}) != len(self.changes):
            raise ValueError("Duplicate successor mutation")
        return self


class GuidePlanningChange(GuideCorrectionChange):
    field_name: Literal["plan_proposal", "prepared_plan"]  # type: ignore[assignment]


class GuideDecisionSuccessorV2(GuideDecisionSuccessor):
    schema_version: Literal["guide_decision_successor.v2"] = "guide_decision_successor.v2"  # type: ignore[assignment]
    owner: Literal["planning"]  # type: ignore[assignment]
    kind: Literal["planning_reconsideration"]  # type: ignore[assignment]
    changes: tuple[GuidePlanningChange, ...]  # type: ignore[assignment]


class GuidePublicReassessmentChange(GuideCorrectionChange):
    field_name: Literal["public_selection"]  # type: ignore[assignment]


class GuideProseChange(GuideCorrectionChange):
    field_name: Literal["prose"]  # type: ignore[assignment]


class GuideProseSuccessorV2(GuideDecisionSuccessor):
    schema_version: Literal["guide_decision_successor.v2"] = "guide_decision_successor.v2"  # type: ignore[assignment]
    owner: Literal["prose"]  # type: ignore[assignment]
    kind: Literal["prose_reconsideration"]  # type: ignore[assignment]
    changes: tuple[GuideProseChange, ...]  # type: ignore[assignment]


class GuidePublicReassessmentSuccessorV2(GuideDecisionSuccessor):
    schema_version: Literal["guide_decision_successor.v2"] = "guide_decision_successor.v2"  # type: ignore[assignment]
    owner: Literal["public_selection"]  # type: ignore[assignment]
    kind: Literal["public_selection_reassessment"]  # type: ignore[assignment]
    changes: tuple[GuidePublicReassessmentChange, ...]  # type: ignore[assignment]


class GuideComponentChange(GuideCorrectionChange):
    field_name: MutationField | Literal["caption", "public_selection", "prose", "roles"]


class GuideComponentSuccessorV3(GuideDecisionSuccessor):
    schema_version: Literal["guide_decision_successor.v3"] = "guide_decision_successor.v3"  # type: ignore[assignment]
    kind: Literal["source_coverage_return", "rank_coverage_return", "caption_return", "public_selection_return", "public_assessment_return", "owner_prose_return", "cast_role_return"]  # type: ignore[assignment]
    owner: Literal["entries", "selection", "caption", "public_selection", "prose"]  # type: ignore[assignment]
    changes: tuple[GuideComponentChange, ...]  # type: ignore[assignment]


def parse_decision_successor_json(value: str | bytes) -> GuideDecisionSuccessor:
    record = json.loads(value)
    schema = record.get("schema_version")
    model = (GuideComponentSuccessorV3 if schema == "guide_decision_successor.v3" else
        GuideDecisionSuccessorV2 if schema == "guide_decision_successor.v2" else GuideDecisionSuccessor)
    if schema == "guide_decision_successor.v2" and record.get("kind") == "public_selection_reassessment":
        model = GuidePublicReassessmentSuccessorV2
    if schema == "guide_decision_successor.v2" and record.get("kind") == "prose_reconsideration":
        model = GuideProseSuccessorV2
    return model.model_validate_json(value)


def validate_decision_successor(
    successor: GuideDecisionSuccessor, request: GuideCorrectionRequest, *,
    admission: GuideCorrectionAdmission, roots: Mapping[str, Path],
    before_records: Mapping[RecordKey, str], after_records: Mapping[RecordKey, str],
) -> None:
    """Compare the full host-extracted owner records, including retained siblings.

    Derived plan/draft wrapper identities are output bindings, not permission to
    change chapter semantics. Their owning finalizers and preservation checks
    remain required separately.
    """
    successor = parse_decision_successor_json(canonical_bytes(successor.model_dump(mode="json")))
    _same((successor.request_sha256, successor.import_specification_sha256),
          (admission.request_sha256, admission.import_specification_sha256), "correction_successor_admission_mismatch")
    _same(digest(request.model_dump(mode="json")), admission.request_sha256, "correction_successor_request_changed")
    _same((successor.parent_run_id, successor.correction_root_run_id, successor.child_run_id,
           successor.page_id, successor.owner, successor.kind),
          (request.parent_run_id, request.correction_root_run_id, request.execution.child_run_id,
           request.page_id, request.owner, request.kind), "correction_successor_identity_mismatch")
    _same(successor.preserved_records, request.preserved_records, "correction_successor_preservation_scope_changed")
    _same(dict(before_records), {(item.target_key, item.field_name): item.canonical_sha256
          for item in admission.parent_records}, "correction_successor_parent_records_stale")
    actual = {key: (before_records.get(key), after_records.get(key)) for key in before_records.keys() | after_records.keys()
              if before_records.get(key) != after_records.get(key)}
    declared = {(item.target_key, item.field_name): (item.before_sha256, item.after_sha256) for item in successor.changes}
    _same(actual, declared, "correction_successor_changes_undeclared")
    allowed = {(item.target_key, item.field_name) for item in request.allowed_mutations}
    if not actual.keys() <= allowed:
        raise CorrectionContractProblem("correction_successor_change_unauthorized")
    for record in request.preserved_records:
        key = record.target_key, record.field_name
        if before_records.get(key) != record.canonical_sha256 or after_records.get(key) != record.canonical_sha256:
            raise CorrectionContractProblem("correction_successor_preserved_record_changed")
    if request.kind == "rank_coverage_reconciliation" and (successor.prose_changed or not successor.binding_only_revalidation):
        raise CorrectionContractProblem("correction_rank_requires_binding_only_revalidation")
    if request.kind == "rank_coverage_return" and (successor.prose_changed or
            successor.owner_decision == "accepted" and not successor.binding_only_revalidation):
        raise CorrectionContractProblem("correction_rank_requires_binding_only_revalidation")
    if set(item.check for item in successor.checks) != set(request.required_checks):
        raise CorrectionContractProblem("correction_successor_check_inventory_incomplete")
    for binding in (*successor.source_additions, *successor.reuse_receipts, *successor.output_artifacts,
                    *(item.artifact for item in successor.checks if item.artifact is not None)):
        verify_artifact_binding(binding, roots)
