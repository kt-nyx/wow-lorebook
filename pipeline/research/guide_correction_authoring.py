"""Preserve old work while an explicitly permitted correction owns narrow output.

Historical whole-page responses keep their original contracts. Current targeted
responses are assembled by the host and retain their real native/derived origin.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self, TypeVar

from pydantic import Field, model_validator

from pipeline.contracts.guide_v2 import ID, SHA256
from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    AuthorDraftPayload,
    AuthorFieldEvidence,
    BoundAuthorProse,
    GuideSelection,
    LinkRepairPayload,
    LoreLinkOccurrence,
    Page,
    PlanProposal,
    PreparedDraft,
    PreparedGuidePlan,
    WriterGap,
    _validate_bound,
    authored_fields,
    bind_author_prose,
    finalize_bound_links,
    finalize_guide_plan,
    frozen_url_fields,
    prepare_unlinked_draft,
    write_phase,
)
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_correction_output import CorrectionOutputV1, TargetedAuthoringPolicyV2
from pipeline.research.library import SourceLibrary
from pipeline.research.models import EditorialModel, Text
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes, digest

CollectionName = Literal["landmarks", "story_invitations", "characters"]
StableField = tuple[str, str, str]
_COLLECTIONS = ("history_sections", "landmarks", "story_invitations", "characters")
_AUTHORED_SUFFIXES: dict[CollectionName, set[str]] = {
    "landmarks": {"name", "type_label", "summary/text"},
    "story_invitations": {"title", "call_to_action/text", "giver_name"},
    "characters": {"default/name", "default/description/text", "revealed/name", "revealed/description/text"},
}
MetadataRow = TypeVar("MetadataRow", AuthorFieldEvidence, LoreLinkOccurrence, WriterGap)


class CorrectionAuthoringProblem(ValueError):
    def __init__(self, code: str, *, required_owner: Literal["basis", "planning"]) -> None:
        super().__init__(code)
        self.code, self.required_owner = code, required_owner


class AuthorizedCardEdit(EditorialModel):
    collection: CollectionName
    card_id: ID
    action: Literal["added", "removed", "updated"]
    allowed_authored_suffixes: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def exact_field_allowance(self) -> Self:
        if (len(set(self.allowed_authored_suffixes)) != len(self.allowed_authored_suffixes)
                or set(self.allowed_authored_suffixes) - _AUTHORED_SUFFIXES[self.collection]):
            raise ValueError("Card correction needs exact supported authored field suffixes")
        if self.action != "updated" and self.allowed_authored_suffixes:
            raise ValueError("Added/removed cards derive their fields; only updates need a field allowance")
        return self


class GuideStructuralDelta(EditorialModel):
    schema_version: Literal["guide_structural_delta.v1"] = "guide_structural_delta.v1"
    prior_draft_sha256: SHA256
    parent_selection_sha256: SHA256
    successor_selection_sha256: SHA256
    edits: list[AuthorizedCardEdit] = Field(min_length=1)


class AuthoringMetadataReindex(EditorialModel):
    path_map: dict[str, str]
    field_evidence: list[AuthorFieldEvidence]
    lore_links: list[LoreLinkOccurrence]
    writer_gaps: list[WriterGap]


class GuideCorrectionAuthoringReceipt(EditorialModel):
    schema_version: Literal["guide_correction_authoring_receipt.v1"] = "guide_correction_authoring_receipt.v1"
    original_draft_payload_sha256: SHA256
    original_bound_prose_sha256: SHA256
    original_plan_sha256: SHA256
    original_selection_sha256: SHA256
    retained_plan_proposal_sha256: SHA256
    successor_bound_prose_sha256: SHA256
    successor_plan_sha256: SHA256
    successor_selection_sha256: SHA256
    original_page_sha256: SHA256
    successor_plain_page_sha256: SHA256
    original_field_evidence_sha256: SHA256
    successor_field_evidence_sha256: SHA256
    original_link_intentions_sha256: SHA256
    successor_raw_link_intentions_sha256: SHA256
    retained_link_repair_sha256: SHA256 | None = None
    compiled_link_proposals_sha256: SHA256 | None
    structural_delta_sha256: SHA256 | None = None
    path_reindex_sha256: SHA256 | None = None
    binding_only_revalidation: bool
    prose_changed: bool
    writing_calls: Literal[0] | None
    writer_phases: Literal[0, 1]
    writer_operation_id: Text | None = None
    links_status: Literal["compiled", "pending"]
    whole_plain_page_preserved: bool
    field_evidence_preserved: bool
    raw_link_intentions_preserved: bool
    unaffected_work_preserved: Literal[True] = True
    fresh_source_review_required: Literal[True] = True
    fresh_distinct_view_reviews_required: Literal[True] = True
    required_reader_context_count: Literal[6] = 6
    fresh_cast_publication_checks_required: Literal[True] = True
    publication_approved: Literal[False] = False

    @model_validator(mode="after")
    def binding_only_preserves_every_payload_component(self) -> Self:
        if self.binding_only_revalidation and (self.prose_changed or self.writer_phases != 0
                or self.writing_calls != 0 or not self.whole_plain_page_preserved
                or not self.field_evidence_preserved or not self.raw_link_intentions_preserved):
            raise ValueError("Binding-only receipt must preserve the whole raw page and proof/intention records")
        return self


class NativeCorrectionOutputProducerV1(EditorialModel):
    kind: Literal["native_correction_output"] = "native_correction_output"
    phase: GuideArtifactBinding
    operation_id: Text
    payload_sha256: SHA256
    delivery_sha256: SHA256


class ExtractedCorrectionOutputProducerV1(EditorialModel):
    kind: Literal["extracted_failed_native"] = "extracted_failed_native"
    extraction: GuideArtifactBinding
    output_sha256: SHA256


class FailedNativeCorrectionOutputProducerV1(EditorialModel):
    kind: Literal["failed_native_correction_output"] = "failed_native_correction_output"
    phase: GuideArtifactBinding
    operation_id: Text
    payload_sha256: SHA256
    delivery_sha256: SHA256


class HostStructuralCorrectionProducerV1(EditorialModel):
    kind: Literal["host_structural_revalidation"] = "host_structural_revalidation"
    owner_state: GuideArtifactBinding
    selection_proposal: GuideArtifactBinding
    output_sha256: SHA256


TargetedOutputProducer = Annotated[
    NativeCorrectionOutputProducerV1 | ExtractedCorrectionOutputProducerV1 | FailedNativeCorrectionOutputProducerV1 | HostStructuralCorrectionProducerV1,
    Field(discriminator="kind"),
]


class FailedCorrectionExtractionV1(EditorialModel):
    schema_version: Literal["failed_correction_extraction.v1"] = "failed_correction_extraction.v1"
    phase: GuideArtifactBinding
    operation_id: Text
    request: GuideArtifactBinding
    response_receipt: GuideArtifactBinding
    prefix_history_sha256: SHA256
    original_delivery_sha256: SHA256
    candidate_payload_sha256: SHA256
    policy_sha256: SHA256
    structural_delta_sha256: SHA256
    output_sha256: SHA256
    fresh_native_answer: Literal[False] = False
    original_failure_preserved: Literal[True] = True


class GuideCorrectionAuthoringReceiptV2(EditorialModel):
    schema_version: Literal["guide_correction_authoring_receipt.v2"] = "guide_correction_authoring_receipt.v2"
    request: GuideArtifactBinding
    predecessor: GuideArtifactBinding
    owner_state: GuideArtifactBinding
    selection: GuideArtifactBinding
    selection_proposal: GuideArtifactBinding
    plan_proposal: GuideArtifactBinding
    prepared_plan: GuideArtifactBinding
    policy_sha256: SHA256
    structural_delta: GuideArtifactBinding
    partial_output: GuideArtifactBinding
    producer: TargetedOutputProducer
    fresh_evidence_ids: list[Text]
    retained_evidence_ids: list[Text]
    structural_owner_evidence_ids: list[Text] = Field(default_factory=list)
    fresh_delivery_sha256: SHA256
    effective_link_derivation: GuideArtifactBinding
    effective_lore_links: GuideArtifactBinding
    original_draft_payload_sha256: SHA256
    original_bound_prose_sha256: SHA256
    original_selection_sha256: SHA256
    original_plan_sha256: SHA256
    retained_plan_proposal_sha256: SHA256
    successor_draft_sha256: SHA256
    successor_bound_prose_sha256: SHA256
    successor_selection_sha256: SHA256
    successor_plan_sha256: SHA256
    prepared_draft_sha256: SHA256
    page_sha256: SHA256
    links_status: Literal["compiled", "pending"]
    writing_calls: Literal[0] | None
    writer_phases: Literal[0, 1]
    writer_operation_id: Text | None
    binding_only_revalidation: Literal[False] = False
    unaffected_work_preserved: Literal[True] = True
    fresh_source_review_required: Literal[True] = True
    fresh_distinct_view_reviews_required: Literal[True] = True
    required_reader_context_count: Literal[6] = 6
    publication_approved: Literal[False] = False


class GuideCorrectionAuthoringReceiptV3(EditorialModel):
    """Bind an unchanged historical recipe to a qualified working operation.

    The separately saved V1/V2 operation keeps its existing hash domain. Its
    original_* fields describe WORKING inputs; predecessor preserves OLD inputs.
    """
    schema_version: Literal["guide_correction_authoring_receipt.v3"] = "guide_correction_authoring_receipt.v3"
    predecessor: GuideArtifactBinding
    qualification: GuideArtifactBinding
    working_bound_prose: GuideArtifactBinding
    working_prepared_draft: GuideArtifactBinding
    operation_receipt: GuideArtifactBinding


class GuideCorrectionAuthoringReceiptV4(GuideCorrectionAuthoringReceiptV2):
    """Targeted assembly whose blocker-only planning return has a new producer."""

    schema_version: Literal["guide_correction_authoring_receipt.v4"] = "guide_correction_authoring_receipt.v4"  # type: ignore[assignment]
    dependent_planning: GuideArtifactBinding


CorrectionOperationReceipt = GuideCorrectionAuthoringReceipt | GuideCorrectionAuthoringReceiptV2


def parse_correction_authoring_receipt(value: Any) -> CorrectionOperationReceipt | GuideCorrectionAuthoringReceiptV3:
    if value.get("schema_version") == "cast_role_authoring_receipt.v1":
        from pipeline.research.guide_cast_role_return import CastRoleAuthoringReceipt
        return CastRoleAuthoringReceipt.model_validate_json(canonical_bytes(value))
    if value.get("schema_version") == "guide_correction_authoring_receipt.v1":
        return GuideCorrectionAuthoringReceipt.model_validate(value)
    if value.get("schema_version") == "guide_correction_authoring_receipt.v2":
        return GuideCorrectionAuthoringReceiptV2.model_validate(value)
    if value.get("schema_version") == "guide_correction_authoring_receipt.v3":
        return GuideCorrectionAuthoringReceiptV3.model_validate(value)
    if value.get("schema_version") == "guide_correction_authoring_receipt.v4":
        return GuideCorrectionAuthoringReceiptV4.model_validate(value)
    raise ValueError("Unsupported correction authoring receipt version")


_HISTORICAL_RECEIPT_INVENTORY = object()


@dataclass(frozen=True)
class VerifiedHistoricalReceiptInventory:
    """Authenticated receipt/hash inventory, without source or delivery authority."""
    envelope: GuideCorrectionAuthoringReceiptV3
    operation: CorrectionOperationReceipt
    record: Any
    working_bound: BoundAuthorProse
    working_prepared: PreparedDraft
    _seal: object
    _snapshot: str

    def validate(self, *, roots: Mapping[str, Any]) -> None:
        from pipeline.research.guide_correction_contracts import verify_artifact_binding

        if (self._seal is not _HISTORICAL_RECEIPT_INVENTORY
                or self._snapshot != _historical_inventory_snapshot(self)):
            raise ValueError("Historical receipt inventory changed after authentication")
        for ref in (self.envelope.predecessor, self.envelope.qualification,
                    self.envelope.working_bound_prose, self.envelope.working_prepared_draft,
                    self.envelope.operation_receipt):
            verify_artifact_binding(ref, roots)


def _historical_inventory_snapshot(value: VerifiedHistoricalReceiptInventory) -> str:
    return digest({key: getattr(value, key).model_dump(mode="json")
                   for key in ("envelope", "operation", "record", "working_bound", "working_prepared")})


def resolve_historical_correction_receipt(
    envelope: GuideCorrectionAuthoringReceiptV3, *, roots: Mapping[str, Any],
) -> VerifiedHistoricalReceiptInventory:
    """Check only serialized identities; current source replay is a separate step."""
    from dataclasses import replace

    from pipeline.research.guide_authoring_artifacts import read_model
    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_owner_inputs import HistoricalCatalogQualificationV1

    old = verify_artifact_binding(envelope.predecessor, roots).value
    if old.get("schema_version") not in {"guide_protected_authoring.v1", "guide_protected_authoring.v2"}:
        raise ValueError("Historical receipt requires its exact OLD protected recipe")
    record = read_model(envelope.qualification, roots, HistoricalCatalogQualificationV1)
    working = read_model(envelope.working_bound_prose, roots, BoundAuthorProse)
    prepared = read_model(envelope.working_prepared_draft, roots, PreparedDraft)
    operation = parse_correction_authoring_receipt(verify_artifact_binding(envelope.operation_receipt, roots).value)
    if isinstance(operation, GuideCorrectionAuthoringReceiptV3):
        raise ValueError("Historical qualification envelopes cannot nest")
    if isinstance(operation, GuideCorrectionAuthoringReceipt) and not operation.binding_only_revalidation:
        raise ValueError("Historical qualification supports V1 binding-only or V2 targeted operations")
    original = read_model(GuideArtifactBinding.model_validate(old["bound_prose"]), roots, BoundAuthorProse)
    _validate_bound(original)
    _validate_bound(working)
    if (record.protected_recipe_sha256 != digest(old)
            or record.working_bound_prose_sha256 != working.bound_prose_sha256
            or record.working_bound_payload_sha256 != digest(working.model_dump(mode="json"))
            or record.working_prepared_draft_sha256 != digest(prepared.model_dump(mode="json"))
            or working.draft != original.draft
            or working.selection_sha256 != original.selection_sha256 or working.plan_sha256 != original.plan_sha256
            or prepared.bound_prose_sha256 != working.bound_prose_sha256
            or prepared.draft_sha256 != working.original_draft_sha256
            or operation.original_draft_payload_sha256 != working.original_draft_sha256
            or operation.original_bound_prose_sha256 != working.bound_prose_sha256
            or operation.original_selection_sha256 != working.selection_sha256
            or operation.original_plan_sha256 != working.plan_sha256
            or (isinstance(operation, GuideCorrectionAuthoringReceiptV2) and operation.predecessor != envelope.predecessor)):
        raise ValueError("Historical receipt changed its OLD/WORKING input channels")
    value = VerifiedHistoricalReceiptInventory(envelope, operation, record, working, prepared,
                                               _HISTORICAL_RECEIPT_INVENTORY, "")
    return replace(value, _snapshot=_historical_inventory_snapshot(value))


def require_current_receipt_qualification(
    inventory: VerifiedHistoricalReceiptInventory, qualification: Any, *, roots: Mapping[str, Any], library: Any,
) -> None:
    """Source-bearing replay requires the independently sealed, repeated check."""
    inventory.validate(roots=roots)
    qualification.validate(library=library)
    if (qualification.record != inventory.record
            or qualification.working_bound != inventory.working_bound
            or qualification.working_prepared != inventory.working_prepared
            or digest(qualification.historical.recipe.model_dump(mode="json")) != inventory.record.protected_recipe_sha256):
        raise ValueError("Historical receipt lacks its exact current source qualification")


def persist_historical_correction_receipt(run: Any, *, protected: Any, qualification: Any,
                                          operation: CorrectionOperationReceipt, page_id: str
                                          ) -> GuideCorrectionAuthoringReceiptV3:
    from pipeline.research.guide_authoring_artifacts import save_record

    qualification.validate(library=run.library)
    if qualification.historical is not protected:
        raise ValueError("Historical qualification belongs to another protected predecessor")
    return GuideCorrectionAuthoringReceiptV3(
        predecessor=save_record(run, protected.recipe, category="protected-authoring", page_id=page_id),
        qualification=save_record(run, qualification.record, category="historical-catalog-qualifications", page_id=page_id),
        working_bound_prose=save_record(run, qualification.working_bound, category="qualified-working-bound", page_id=page_id),
        working_prepared_draft=save_record(run, qualification.working_prepared, category="qualified-working-prepared", page_id=page_id),
        operation_receipt=save_record(run, operation, category="authoring-operations", page_id=page_id))


@dataclass(frozen=True)
class CorrectionAuthoringResult:
    plan: PreparedGuidePlan
    bound: BoundAuthorProse
    prepared: PreparedDraft
    receipt: GuideCorrectionAuthoringReceipt | GuideCorrectionAuthoringReceiptV2
    writer_phase: Any = None
    targeted_producer: TargetedOutputProducer | None = None
    original_records: Mapping[str, dict[str, Any]] | None = None
    effective_link_derivation: Any = None


def _header(selection: GuideSelection) -> dict[str, Any]:
    return selection.model_dump(mode="json", exclude={
        "inventory_complete", "inventory_gaps", "landmarks", "story_invitations", "characters"})


def _plan_semantics(plan: PreparedGuidePlan) -> dict[str, Any]:
    return {"mode": plan.mode, "plan": plan.plan.model_dump(mode="json", exclude={
        "selected_landmark_ids", "selected_story_variant_ids", "selected_character_ids", "unresolved_questions"}),
        "single_chapter_justification": plan.single_chapter_justification,
        "single_chapter_sources": [item.model_dump(mode="json") for item in plan.single_chapter_sources]}


def refinalize_correction_plan(
    proposal: PlanProposal, *, parent_plan: PreparedGuidePlan, parent_selection: GuideSelection,
    parent_plan_proposal_sha256: str,
    selection: GuideSelection, depiction_key: str, library: SourceLibrary,
    offered_evidence_ids: Collection[str], required_account_keys: Collection[str],
    allowed_account_keys: Collection[str], rank_requirement_effects: Any = None,
    retained_plan_arguments: Mapping[str, Any] | None = None,
) -> PreparedGuidePlan:
    """Rebuild derived bindings; a new authored chapter is a planning return."""
    if digest(proposal.model_dump(mode="json")) != parent_plan_proposal_sha256:
        raise CorrectionAuthoringProblem("planning_return_required", required_owner="planning")
    if (_header(parent_selection) != _header(selection)
            or depiction_key != parent_plan.plan.depiction_key):
        raise CorrectionAuthoringProblem("basis_return_required", required_owner="basis")
    if (parent_plan.selection_sha256 != digest(parent_selection.model_dump(mode="json"))
            or parent_plan.plan_sha256 != digest(parent_plan.plan.model_dump(mode="json"))):
        raise ValueError("Original prepared plan or selection bindings changed")
    covered = {key for chapter in proposal.chapters for key in chapter.account_keys}
    if set(required_account_keys) - covered or covered - set(allowed_account_keys):
        raise CorrectionAuthoringProblem("planning_return_required", required_owner="planning")
    if retained_plan_arguments is not None and rank_requirement_effects is not None:
        raise ValueError("Plan refinalization cannot mix independent metadata authority contexts")
    plan_arguments = (dict(retained_plan_arguments) if retained_plan_arguments is not None else
        rank_requirement_effects.plan_arguments() if rank_requirement_effects is not None else {})
    result = finalize_guide_plan(proposal, selection=selection, depiction_key=depiction_key,
        library=library, offered_evidence_ids=offered_evidence_ids,
        required_account_keys=required_account_keys, allowed_account_keys=allowed_account_keys,
        mode=parent_plan.mode, rank_requirement_effects=rank_requirement_effects, **plan_arguments)
    if _plan_semantics(result) != _plan_semantics(parent_plan):
        raise CorrectionAuthoringProblem("planning_return_required", required_owner="planning")
    return result


def validate_dependent_planning_proposal(proposal: PlanProposal, *, request: Any,
        prior_proposal: PlanProposal, current_questions: Collection[Any]) -> None:
    """Only a predeclared exact legacy link can retire an old plan blocker."""
    from pipeline.research.guide_correction_contracts import GuideCorrectionRequestV4

    if not isinstance(request, GuideCorrectionRequestV4) or request.dependent_planning is None:
        raise ValueError("Native dependent planning requires an admitted V4 scope")
    scope = request.dependent_planning
    original = prior_proposal.model_dump(mode="json")
    updated = proposal.model_dump(mode="json")
    if digest(original) != scope.parent_proposal_sha256:
        raise ValueError("Dependent planning has a stale original proposal")
    if {key: value for key, value in updated.items() if key != "unresolved_questions"} != {
            key: value for key, value in original.items() if key != "unresolved_questions"}:
        raise ValueError("Dependent planning cannot change History or unrelated planning fields")
    questions = {question.key: question for question in current_questions}
    if len(questions) != len(current_questions):
        raise ValueError("Dependent planning has ambiguous current owner questions")
    linked = {link.blocker_text: link for link in scope.question_links}
    for text, link in linked.items():
        if (text not in prior_proposal.unresolved_questions
                or request.question_revisions.get(link.question_key) != link.question_sha256):
            raise ValueError("Dependent planning link lacks its exact admitted source origin")
    expected = []
    for blocker in prior_proposal.unresolved_questions:
        link = linked.get(blocker)
        question = questions.get(link.question_key) if link is not None else None
        if link is not None and question is None:
            raise ValueError("Dependent planning lost its linked owner question")
        if question is None or question.status != "resolved":
            expected.append(blocker)
    if proposal.unresolved_questions != expected:
        raise ValueError("Dependent planning must preserve unrelated blockers and retire only exact answered links")


@dataclass(frozen=True)
class DependentPlanningReturn:
    proposal: PlanProposal
    plan: PreparedGuidePlan
    producer: GuideArtifactBinding
    receipt: GuideArtifactBinding


def run_dependent_planning_return(run: Any, *, request: Any, prior_proposal: PlanProposal,
        parent_plan: PreparedGuidePlan, selection: GuideSelection, current_questions: Collection[Any],
        packet: dict[str, Any], depiction_key: str, offered_evidence_ids: Collection[str],
        required_account_keys: Collection[str], allowed_account_keys: Collection[str],
        max_turns: int) -> DependentPlanningReturn:
    """Use the normal planner and shared accounting inside the same transaction."""
    from pipeline.research.guide_authoring import plan_phase
    from pipeline.research.guide_owner_inputs import owner_producer_binding

    def check(proposal: PlanProposal, ids: set[str]) -> None:
        validate_dependent_planning_proposal(proposal, request=request,
            prior_proposal=prior_proposal, current_questions=current_questions)
        finalized = finalize_guide_plan(proposal, selection=selection, depiction_key=depiction_key,
            library=run.library, offered_evidence_ids=ids,
            required_account_keys=required_account_keys, allowed_account_keys=allowed_account_keys,
            mode=parent_plan.mode)
        if _plan_semantics(finalized) != _plan_semantics(parent_plan):
            raise ValueError("Dependent planning cannot change retained chapter semantics")

    scope = request.dependent_planning
    body = {**packet, "subject": {"id": selection.page_id},
        "required_chapter_account_keys": sorted(required_account_keys),
        "allowed_chapter_account_keys": sorted(allowed_account_keys),
        "retained_plan_proposal": prior_proposal.model_dump(mode="json"),
        "dependent_planning_scope": scope.model_dump(mode="json"),
        "current_owner_questions": [question.model_dump(mode="json") for question in current_questions],
        "instruction": "Keep all planning fields exactly. Remove an old blocker only through its supplied exact linked resolved source-owner question; keep every unrelated blocker. No answer is inferred from similar wording."}
    phase = plan_phase(run, selection=selection, depiction_key=depiction_key, packet=body,
        name="guide-plan-0", max_turns=max_turns, mode=parent_plan.mode,
        allow_source_tools=False, semantic_validator=check)
    proposal = phase.payload
    check(proposal, set(phase.offered))
    plan = finalize_guide_plan(proposal, selection=selection, depiction_key=depiction_key,
        library=run.library, offered_evidence_ids=set(phase.offered), required_account_keys=required_account_keys,
        allowed_account_keys=allowed_account_keys, mode=parent_plan.mode)
    producer = owner_producer_binding(run, phase.artifact_path)
    path = "correction/dependent-planning-return.json"
    run.save(path, {"schema_version": "guide_dependent_planning_return.v1",
        "request_sha256": digest(request.model_dump(mode="json")),
        "parent_proposal_sha256": digest(prior_proposal.model_dump(mode="json")),
        "producer": producer.model_dump(mode="json"),
        "proposal_sha256": digest(proposal.model_dump(mode="json")),
        "current_question_revisions": {question.key: digest(question.model_dump(mode="json")) for question in current_questions},
        "source_discovery": False})
    return DependentPlanningReturn(proposal, plan, producer, owner_producer_binding(run, path))


def verify_dependent_planning_return(binding: GuideArtifactBinding, request: Any, *,
        prior_proposal: PlanProposal, current_questions: Collection[Any],
        roots: Mapping[str, Any], native_origins: Mapping[str, str] | None = None) -> PlanProposal:
    """Cold replay checks the actual new planner, never relabels the old call."""
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV4,
        verify_artifact_binding,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_owner_inputs import verify_native_producer

    if not isinstance(request, GuideCorrectionRequestV4) or request.dependent_planning is None:
        raise ValueError("Dependent planning proof requires its exact V4 request")
    receipt = verify_artifact_binding(binding, roots).value
    root = _Root(binding.root_id, roots[binding.root_id])
    if root.read(binding.path, manifested=True)[1] != binding:
        raise ValueError("Dependent planning receipt is not manifested")
    producer = GuideArtifactBinding.model_validate(receipt["producer"])
    planner_root = _Root(producer.root_id, roots[producer.root_id])
    origin_id = (native_origins or {}).get(planner_root.root_id, planner_root.root_id)
    origin = planner_root if origin_id == planner_root.root_id else _Root(origin_id, roots[origin_id])
    phase = _completed_phase(planner_root, producer.path, origin=origin if origin is not planner_root else None)
    verify_native_producer(origin, phase)
    if planner_root.read(producer.path, manifested=True)[1] != producer:
        raise ValueError("Dependent planning producer binding changed")
    proposal = PlanProposal.model_validate(phase.artifact["payload"])
    if (receipt.get("schema_version") != "guide_dependent_planning_return.v1"
            or receipt.get("request_sha256") != digest(request.model_dump(mode="json"))
            or receipt.get("parent_proposal_sha256") != digest(prior_proposal.model_dump(mode="json"))
            or receipt.get("proposal_sha256") != digest(proposal.model_dump(mode="json"))
            or receipt.get("source_discovery") is not False
            or phase.packet.get("dependent_planning_scope") != request.dependent_planning.model_dump(mode="json")
            or phase.packet.get("retained_plan_proposal") != prior_proposal.model_dump(mode="json")
            or phase.packet.get("current_owner_questions") != [question.model_dump(mode="json") for question in current_questions]
            or receipt.get("current_question_revisions") != {
                question.key: digest(question.model_dump(mode="json")) for question in current_questions}):
        raise ValueError("Dependent planning return changed its admitted questions, scope or producer")
    validate_dependent_planning_proposal(proposal, request=request,
        prior_proposal=prior_proposal, current_questions=current_questions)
    return proposal


def _original_draft(raw: Mapping[str, Any], prior_bound: BoundAuthorProse, library: SourceLibrary) -> AuthorDraftPayload:
    _validate_bound(prior_bound, library)
    draft = AuthorDraftPayload.model_validate(deepcopy(dict(raw)))
    if draft.model_dump(mode="json") != prior_bound.draft.model_dump(mode="json"):
        raise ValueError("Correction must use the exact retained raw AuthorDraftPayload")
    return draft


def _compile(bound: BoundAuthorProse, proposals: Collection[LoreLinkOccurrence], library: SourceLibrary) -> PreparedDraft:
    try:
        return finalize_bound_links(bound, proposals, library=library)
    except ValueError as error:
        return prepare_unlinked_draft(bound, str(error))


def _receipt(
    *, raw: Mapping[str, Any], prior: BoundAuthorProse, proposal: PlanProposal,
    plan: PreparedGuidePlan, bound: BoundAuthorProse, prepared: PreparedDraft,
    binding_only: bool, retained_repair: LinkRepairPayload | None = None,
    delta: GuideStructuralDelta | None = None, reindex: AuthoringMetadataReindex | None = None,
    writer_operation_id: str | None = None,
) -> GuideCorrectionAuthoringReceipt:
    return GuideCorrectionAuthoringReceipt(
        original_draft_payload_sha256=digest(dict(raw)), original_bound_prose_sha256=prior.bound_prose_sha256,
        original_plan_sha256=prior.plan_sha256, original_selection_sha256=prior.selection_sha256,
        retained_plan_proposal_sha256=digest(proposal.model_dump(mode="json")),
        successor_bound_prose_sha256=bound.bound_prose_sha256, successor_plan_sha256=plan.plan_sha256,
        successor_selection_sha256=bound.selection_sha256,
        original_page_sha256=digest(prior.draft.page.model_dump(mode="json")),
        successor_plain_page_sha256=digest(bound.draft.page.model_dump(mode="json")),
        original_field_evidence_sha256=digest([item.model_dump(mode="json") for item in prior.draft.field_evidence]),
        successor_field_evidence_sha256=digest([item.model_dump(mode="json") for item in bound.draft.field_evidence]),
        original_link_intentions_sha256=digest([item.model_dump(mode="json") for item in prior.draft.lore_links]),
        successor_raw_link_intentions_sha256=digest([item.model_dump(mode="json") for item in bound.draft.lore_links]),
        retained_link_repair_sha256=digest(retained_repair.model_dump(mode="json")) if retained_repair else None,
        compiled_link_proposals_sha256=prepared.link_proposals_sha256,
        structural_delta_sha256=digest(delta.model_dump(mode="json")) if delta else None,
        path_reindex_sha256=digest(reindex.model_dump(mode="json")) if reindex else None,
        binding_only_revalidation=binding_only,
        prose_changed=authored_fields(prior.draft.page) != authored_fields(bound.draft.page),
        writing_calls=0 if binding_only else None,
        writer_phases=0 if binding_only else 1, writer_operation_id=writer_operation_id,
        links_status="pending" if prepared.status == "links_pending" else "compiled",
        whole_plain_page_preserved=prior.draft.page == bound.draft.page,
        field_evidence_preserved=prior.draft.field_evidence == bound.draft.field_evidence,
        raw_link_intentions_preserved=prior.draft.lore_links == bound.draft.lore_links,
    )


def rebind_unchanged_author_draft(
    *, original_draft_payload: Mapping[str, Any], prior_bound: BoundAuthorProse,
    plan_proposal: PlanProposal, parent_plan: PreparedGuidePlan, parent_selection: GuideSelection,
    parent_plan_proposal_sha256: str,
    selection: GuideSelection, depiction_key: str, library: SourceLibrary,
    offered_evidence_ids: Collection[str], lore_targets: list[ApprovedLoreTarget],
    source_packet: dict[str, Any], required_account_keys: Collection[str], allowed_account_keys: Collection[str],
    retained_link_repair: LinkRepairPayload | None = None,
    prior_prepared: PreparedDraft | None = None, retained_link_derivation: Any = None,
    host_owner_inputs: Any = None, rank_requirement_effects: Any = None,
    aag_caption: Any = None,
) -> CorrectionAuthoringResult:
    """Use the exact old payload, without a writer or edited wrapper hashes."""
    draft = _original_draft(original_draft_payload, prior_bound, library)
    if (prior_bound.plan_sha256 != parent_plan.plan_sha256
            or prior_bound.selection_sha256 != digest(parent_selection.model_dump(mode="json"))):
        raise ValueError("Raw manuscript belongs to different original plan/selection wrappers")
    if host_owner_inputs is not None:
        from pipeline.research.guide_correction_assembly import (
            HOST_STRUCTURAL_SOURCE_POLICY,
            _host_structural_source_packet,
        )
        from pipeline.research.guide_delivery import merge_original_records, packet_original_records
        from pipeline.research.guide_owner_inputs import VerifiedGuideOwnerInputs

        if not isinstance(host_owner_inputs, VerifiedGuideOwnerInputs):
            raise ValueError("Binding-only host source projection needs its qualified owner")
        host_owner_inputs.validate()
        if host_owner_inputs.selection != selection:
            raise ValueError("Binding-only host source projection changed selection")
        required_ids = set(prior_bound.offered_evidence_ids) | _structural_owner_ids(host_owner_inputs)
        records = merge_original_records(host_owner_inputs.source_records, packet_original_records(prior_bound.source_packet))
        source_packet = deepcopy(source_packet)
        source_packet.setdefault("host_structural_source_closure", {"policy": HOST_STRUCTURAL_SOURCE_POLICY})
        source_packet, offered_evidence_ids = _host_structural_source_packet(source_packet, library=library,
            required_ids=required_ids, qualified_records=records)
    plan = refinalize_correction_plan(plan_proposal, parent_plan=parent_plan, parent_selection=parent_selection,
        parent_plan_proposal_sha256=parent_plan_proposal_sha256,
        selection=selection, depiction_key=depiction_key, library=library, offered_evidence_ids=offered_evidence_ids,
        required_account_keys=required_account_keys, allowed_account_keys=allowed_account_keys,
        rank_requirement_effects=rank_requirement_effects)
    bound = bind_author_prose(draft, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=offered_evidence_ids, lore_targets=lore_targets, source_packet=source_packet,
        rank_requirement_effects=rank_requirement_effects, aag_caption=aag_caption)
    if bound.draft.model_dump(mode="json") != prior_bound.draft.model_dump(mode="json"):
        raise ValueError("Binding-only correction changed raw page, proof, gaps or link intentions")
    proposals = draft.lore_links
    effective_derivation = None
    if retained_link_derivation is not None:
        from pipeline.research.guide_correction_assembly import _old_effective
        from pipeline.research.guide_correction_output import EffectiveLinkDerivationV1

        if prior_prepared is None:
            raise ValueError("Retained host links require their exact prepared predecessor")
        proposals = _old_effective(prior_bound, prior_prepared, retained_link_repair, retained_link_derivation, library)
        effective_derivation = EffectiveLinkDerivationV1(
            original_bound_prose_sha256=prior_bound.bound_prose_sha256,
            original_raw_proposals_sha256=digest([row.model_dump(mode="json") for row in draft.lore_links]),
            retained_repair_sha256=digest(retained_link_repair.model_dump(mode="json")) if retained_link_repair else None,
            retained_derivation_sha256=digest(retained_link_derivation.model_dump(mode="json")),
            original_effective_proposals_sha256=digest([row.model_dump(mode="json") for row in proposals]),
            successor_bound_prose_sha256=bound.bound_prose_sha256,
            successor_raw_proposals_sha256=digest([row.model_dump(mode="json") for row in bound.draft.lore_links]),
            effective_proposals_sha256=digest([row.model_dump(mode="json") for row in proposals]),
            path_map=reindex_authoring_metadata(draft, bound.draft.page).path_map,
            preserved_fields=[_stable_field(draft.page, row.field_path) for row in draft.lore_links])
    elif retained_link_repair is not None:
        retained_link_repair = LinkRepairPayload.model_validate(retained_link_repair.model_dump(mode="json"))
        if (retained_link_repair.bound_prose_sha256 != prior_bound.bound_prose_sha256
                or lore_targets != prior_bound.lore_targets):
            raise ValueError("Retained link repair changed its old producer, target or source context")
        if draft.lore_links and not retained_link_repair.lore_links:
            raise ValueError("Retained repair removed all original link intentions")
        proposals = retained_link_repair.lore_links
    prepared = _compile(bound, proposals, library)
    if rank_requirement_effects is not None and (prior_prepared is None or prepared.page != prior_prepared.page):
        raise ValueError("Rank requirement return changed retained prose or effective links")
    receipt = _receipt(raw=original_draft_payload, prior=prior_bound, proposal=plan_proposal,
        plan=plan, bound=bound, prepared=prepared, binding_only=True,
        retained_repair=None if retained_link_derivation is not None else retained_link_repair)
    return CorrectionAuthoringResult(plan, bound, prepared, receipt, effective_link_derivation=effective_derivation)


def prepare_structural_delta(
    prior_draft: AuthorDraftPayload, *, parent_selection: GuideSelection,
    selection: GuideSelection, edits: Collection[AuthorizedCardEdit],
) -> GuideStructuralDelta:
    """Bind exact authorized cards; do not derive permission from a new page."""
    if _header(parent_selection) != _header(selection):
        raise CorrectionAuthoringProblem("basis_return_required", required_owner="basis")
    edits = [AuthorizedCardEdit.model_validate(item.model_dump(mode="json")) for item in edits]
    by_key: dict[tuple[str, str], AuthorizedCardEdit] = {(item.collection, item.card_id): item for item in edits}
    if len(by_key) != len(edits):
        raise ValueError("Structural correction repeats a card authorization")
    for collection in _AUTHORED_SUFFIXES:
        before = {item.id: item.model_dump(mode="json") for item in getattr(parent_selection, collection)}
        after = {item.id: item.model_dump(mode="json") for item in getattr(selection, collection)}
        for card_id in before.keys() | after.keys():
            edit = by_key.get((collection, card_id))
            action = "added" if card_id not in before else "removed" if card_id not in after else "updated"
            if edit is not None and edit.action != action:
                raise ValueError("Card authorization does not match its actual structural delta")
            if before.get(card_id) != after.get(card_id) and edit is None:
                raise ValueError("Selected structure changed outside the authorized cards")
        if any(key[0] == collection and key[1] not in before.keys() | after.keys() for key in by_key):
            raise ValueError("Structural correction authorizes an unknown card")
    return GuideStructuralDelta(prior_draft_sha256=digest(prior_draft.model_dump(mode="json")),
        parent_selection_sha256=digest(parent_selection.model_dump(mode="json")),
        successor_selection_sha256=digest(selection.model_dump(mode="json")), edits=edits)


def _stable_field(page: Page, path: str) -> StableField:
    parts = path.strip("/").split("/")
    if len(parts) >= 2 and parts[0] in _COLLECTIONS and parts[1].isdigit():
        items = getattr(page, parts[0], [])
        index = int(parts[1])
        if index >= len(items):
            raise ValueError("Correction metadata names an unavailable original card/chapter index")
        return parts[0], items[index].id, "/".join(parts[2:])
    return "", "", path


def _path_for(page: Page, key: StableField) -> str | None:
    collection, card_id, suffix = key
    if not collection:
        return suffix
    index = next((i for i, item in enumerate(getattr(page, collection, [])) if item.id == card_id), None)
    return None if index is None else f"/{collection}/{index}" + ("/" + suffix if suffix else "")


def reindex_authoring_metadata(prior: AuthorDraftPayload, page: Page) -> AuthoringMetadataReindex:
    """Reindex retained proof/link/gap paths by stable identity; never assemble prose."""
    paths = dict.fromkeys([*authored_fields(prior.page), *frozen_url_fields(prior.page),
        *(item.field_path for item in prior.field_evidence), *(item.field_path for item in prior.lore_links),
        *(item.field_path for item in prior.writer_gaps)])
    mapping = {path: destination for path in paths
               if (destination := _path_for(page, _stable_field(prior.page, path))) is not None}
    def moved(items: Collection[MetadataRow]) -> list[MetadataRow]:
        return [item.model_copy(update={"field_path": mapping[item.field_path]}, deep=True)
                for item in items if item.field_path in mapping]
    return AuthoringMetadataReindex(path_map=mapping, field_evidence=moved(prior.field_evidence),
        lore_links=moved(prior.lore_links), writer_gaps=moved(prior.writer_gaps))


def _metadata(items: Collection[Any], page: Page) -> dict[StableField, list[dict[str, Any]]]:
    result: dict[StableField, list[dict[str, Any]]] = {}
    for item in items:
        result.setdefault(_stable_field(page, item.field_path), []).append(item.model_dump(mode="json", exclude={"field_path"}))
    return result


def validate_correction_draft(
    bound: BoundAuthorProse, *, prior_draft: AuthorDraftPayload, delta: GuideStructuralDelta,
) -> AuthoringMetadataReindex:
    """Preserve unapproved full-page work across explicitly authorized card edits."""
    _validate_bound(bound)
    delta = GuideStructuralDelta.model_validate(delta.model_dump(mode="json"))
    if (delta.prior_draft_sha256 != digest(prior_draft.model_dump(mode="json"))
            or delta.successor_selection_sha256 != bound.selection_sha256):
        raise ValueError("Structural correction changed its frozen manuscript or selected entries")
    before, after = prior_draft.page, bound.draft.page
    edits: dict[tuple[str, str], AuthorizedCardEdit] = {(item.collection, item.card_id): item for item in delta.edits}
    for collection in _COLLECTIONS:
        old_ids = [item.id for item in getattr(before, collection, [])]
        new_ids = [item.id for item in getattr(after, collection, [])]
        added = {key[1] for key, edit in edits.items() if key[0] == collection and edit.action == "added"}
        removed = {key[1] for key, edit in edits.items() if key[0] == collection and edit.action == "removed"}
        if (set(new_ids) - set(old_ids) != added or set(old_ids) - set(new_ids) != removed
                or [key for key in old_ids if key not in removed] != [key for key in new_ids if key not in added]):
            raise ValueError("Structural correction changed unapproved card/chapter identity or retained relative order")
    def allowed(key: StableField) -> bool:
        edit = edits.get(key[:2])
        return edit is not None and (edit.action in {"added", "removed"} or key[2] in edit.allowed_authored_suffixes)
    old_fields = {_stable_field(before, path): text for path, text in authored_fields(before).items()}
    new_fields = {_stable_field(after, path): text for path, text in authored_fields(after).items()}
    for key in old_fields.keys() | new_fields.keys():
        if not allowed(key) and old_fields.get(key) != new_fields.get(key):
            raise ValueError("Structural correction changed untouched authored text: " + str(key))
    for label, old_items, new_items in (
        ("field_evidence", prior_draft.field_evidence, bound.draft.field_evidence),
        ("link intentions", prior_draft.lore_links, bound.draft.lore_links),
        ("writer gaps", prior_draft.writer_gaps, bound.draft.writer_gaps),
    ):
        old, new = _metadata(old_items, before), _metadata(new_items, after)
        old_urls = {_stable_field(before, path): value for path, value in frozen_url_fields(before).items()}
        new_urls = {_stable_field(after, path): value for path, value in frozen_url_fields(after).items()}
        for key in old.keys() | new.keys():
            metadata_proof_changed = (label == "field_evidence" and key[:2] in edits
                and (key in old_urls or key in new_urls) and old_urls.get(key) != new_urls.get(key))
            if not allowed(key) and not metadata_proof_changed and old.get(key) != new.get(key):
                raise ValueError("Structural correction changed untouched " + label + ": " + str(key))
    return reindex_authoring_metadata(prior_draft, after)


def write_corrected_author_draft(
    run: Any, *, original_draft_payload: Mapping[str, Any], prior_bound: BoundAuthorProse,
    plan_proposal: PlanProposal, parent_plan: PreparedGuidePlan, parent_selection: GuideSelection,
    parent_plan_proposal_sha256: str,
    plan: PreparedGuidePlan, selection: GuideSelection,
    delta: GuideStructuralDelta, packet: dict[str, Any], lore_targets: list[ApprovedLoreTarget],
    max_turns: int, name: str = "guide-correction-draft-0",
    basis: Any = None, owner_inputs: Any = None,
) -> CorrectionAuthoringResult:
    """Use the existing whole-page writer and its existing role/phase allowance."""
    prior = _original_draft(original_draft_payload, prior_bound, run.library)
    if (delta.prior_draft_sha256 != digest(prior.model_dump(mode="json"))
            or delta.parent_selection_sha256 != prior_bound.selection_sha256
            or delta.successor_selection_sha256 != digest(selection.model_dump(mode="json"))):
        raise ValueError("Correction writer received a stale structural allowance")
    if delta != prepare_structural_delta(prior, parent_selection=parent_selection, selection=selection, edits=delta.edits):
        raise ValueError("Correction writer received a changed structural delta")
    if (digest(plan_proposal.model_dump(mode="json")) != parent_plan_proposal_sha256
            or prior_bound.plan_sha256 != parent_plan.plan_sha256
            or _plan_semantics(plan) != _plan_semantics(parent_plan)):
        raise CorrectionAuthoringProblem("planning_return_required", required_owner="planning")
    if (basis is None) != (owner_inputs is None):
        raise ValueError("Structural writing needs both the actual basis and verified owner inputs")
    if owner_inputs is not None:
        from pipeline.research.guide_authoring import _attach_lore_link_witnesses
        from pipeline.research.guide_delivery import packet_original_records
        from pipeline.research.guide_owner_inputs import (
            handoff_sources,
            persist_current_owner_inputs,
        )
        from pipeline.research.guide_research import guide_publication_scope_packet
        from pipeline.research.guide_workflow import (
            validate_authoring_owner_inputs,
            writer_assignment_packet,
        )
        from pipeline.research.guide_writer_context import build_writer_assignment
        from pipeline.research.packets import referenced_evidence

        authority = validate_authoring_owner_inputs(owner_inputs, basis, selection,
            library=run.library, extra_packet=packet)
        assignment = build_writer_assignment(basis, selection, owner_inputs.entries, owner_inputs.selection_proposal,
            plan_proposal=plan_proposal, prepared_plan=plan, publication_scope={
                **basis.source_packet.get("publication_scope", {}),
                **guide_publication_scope_packet(basis, offered_evidence_ids=authority)})
        # The whole-page return still carries protected old fields and useful
        # link intentions. Deliver their actual original proofs, not old handles.
        witnesses = _attach_lore_link_witnesses(prior_bound, prior.lore_links, library=run.library)
        required = set(assignment.required_original_ids) | referenced_evidence(prior, witnesses.assembled_proposals)
        state_path = persist_current_owner_inputs(run, owner_inputs, depiction_key=plan.plan.depiction_key)
        run.save(f"editorial/{selection.page_id}/{name}-assignment.json", {
            "schema_version": "guide_writer_assignment.v1", "context": assignment.context.model_dump(mode="json"),
            "required_original_ids": sorted(required), "owner_input_state_path": state_path,
            "owner_snapshot_sha256": owner_inputs.snapshot_sha256, "plan_sha256": plan.plan_sha256})
        packet, lore_targets = writer_assignment_packet(assignment, library=run.library,
            original_sources=handoff_sources(owner_inputs, packet_original_records(packet), required,
                max_chars=run.config.editorial_input_target, max_records=1024, library=run.library))
    body = {**packet, "prior_manuscript": prior.page.model_dump(mode="json"),
        "prior_field_evidence": [item.model_dump(mode="json") for item in prior.field_evidence],
        "prior_link_proposals": [item.model_dump(mode="json") for item in prior.lore_links],
        "prior_writer_gaps": [item.model_dump(mode="json") for item in prior.writer_gaps],
        "structural_correction": delta.model_dump(mode="json")}
    def bind(value: Any, ids: Collection[str]) -> BoundAuthorProse:
        result = bind_author_prose(AuthorDraftPayload.model_validate(value.model_dump(mode="json")),
            prepared_plan=plan, selection=selection, library=run.library,
            offered_evidence_ids=ids, lore_targets=lore_targets, source_packet=body)
        validate_correction_draft(result, prior_draft=prior, delta=delta)
        return result
    remaining = run.remaining_before_phase(f"{selection.page_id}-writer", f"{selection.page_id}-{name}")
    if remaining < 1 or max_turns < 1:
        raise ResearchRuntimeError("Writer allowance exhausted before structural correction")
    phase = write_phase(run, selection=selection, prepared_plan=plan, packet=body,
        max_turns=min(max_turns, remaining), name=name, semantic_validator=bind)
    bound = bind(phase.payload, phase.offered)
    reindex = reindex_authoring_metadata(prior, bound.draft.page)
    prepared = _compile(bound, bound.draft.lore_links, run.library)
    receipt = _receipt(raw=original_draft_payload, prior=prior_bound, proposal=plan_proposal,
        plan=plan, bound=bound, prepared=prepared, binding_only=False, delta=delta, reindex=reindex,
        writer_operation_id=phase.operation_id)
    return CorrectionAuthoringResult(plan, bound, prepared, receipt, phase)


TARGETED_WRITE_INSTRUCTION = """Return only the explicitly authorized correction output.
The host copies every untouched field, proof, link and warning from its verified
producer. Do not return a whole page, untouched chapters/cards, arbitrary indices
or extra fields. The supplied targeted_correction allowance freezes the exact
collection/card IDs, permitted authored suffixes and old warning keys you own.
Added cards carry the supplied existing typed card structure plus authored prose;
updates carry only allowed authored leaves. Removed cards have no output slot.
Metadata uses stable collection/card IDs and field suffixes, never array indices.
Supply exact field evidence and link intentions for your authored leaves only.
Every factual citation and link witness must be an original literally supplied in
this request/history. An old proof or host inventory alone is not fresh delivery.
For each authorized old warning preserve its key/materiality and every unresolved
prerequisite; return only its allowed explanation/evidence/relocation. Do not omit
required warning updates, resolve the owning question, remove/demote a warning or
edit another warning in the same section. The host owns selected maps, faction,
destinations, roles, disclosure, assembly order and final metadata indices.
Invalid new evidence or links receive bounded feedback on this same narrow output.
If a frozen section warning has card_id=null and several related card_ids, keep
card_id=null and its exact old section path. Do not choose a faction/card or
relocate that note; a shared question grants no additional card-writing rights.
Do not fix an error by copying or changing untouched work. Submit the correction.
"""


def _authenticated_action(phase_binding: GuideArtifactBinding, operation_id: str, *,
                          roots: Mapping[str, Any], page_id: str, terminal: str,
                          native_origins: Mapping[str, str] | None = None) -> tuple[Any, Any, dict[str, Any], list[dict[str, Any]]]:
    """Authenticate one declared action, including an earlier rejected prefix."""
    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_owner_inputs import authenticated_native_action
    from pipeline.research.runtime import canonical_bytes

    root = _Root(phase_binding.root_id, roots[phase_binding.root_id])
    phase = verify_artifact_binding(phase_binding, roots).value
    if phase_binding.json_member is not None or phase_binding.path not in root.files:
        raise ValueError("Correction producer requires its whole manifested history-bearing phase")
    if "header" in phase:
        if phase["header"]["subject_id"] != page_id:
            raise ValueError("Correction native history belongs to another subject")
        packet = json.loads(phase["history"][0]["content"])
    else:
        packet = phase["phase_packet"]
        if (phase["frozen_digest"] != root.manifest["frozen_digest"]
                or phase["input_digest"] != digest({"packet": packet, "prior_history": None,
                                                    "authorized_registry_corrections": None})
                or phase["terminal"] != terminal):
            raise ValueError("Failed correction phase changed its frozen request")
        if packet.get("guide_selection", {}).get("page_id") != page_id:
            raise ValueError("Failed correction native history belongs to another subject")
    origin_id = (native_origins or {}).get(root.root_id, root.root_id)
    origin = root if origin_id == root.root_id else _Root(origin_id, roots[origin_id])
    action, history = authenticated_native_action(origin, operation_id, phase["history"])
    if action.get("name") != terminal or not history or canonical_bytes(packet).decode() != history[0].get("content"):
        raise ValueError("Correction native action changed its exact terminal or packet prefix")
    return root, origin, action, history


def authenticate_targeted_output(producer: TargetedOutputProducer, output: CorrectionOutputV1, *,
                                 roots: Mapping[str, Any], page_id: str,
                                 native_origins: Mapping[str, str] | None = None) -> dict[str, dict[str, Any]]:
    from pipeline.research.guide_authoring_artifacts import read_model

    if isinstance(producer, HostStructuralCorrectionProducerV1):
        from pipeline.research.guide_correction_contracts import verify_artifact_binding
        from pipeline.research.guide_owner_inputs import parse_owner_input_state

        state = parse_owner_input_state(verify_artifact_binding(producer.owner_state, roots).value)
        verify_artifact_binding(producer.selection_proposal, roots)
        if (state.page_id != page_id or state.selection is None
                or state.producers.selection_proposal != producer.selection_proposal
                or output.card_outputs or output.gap_updates
                or producer.output_sha256 != digest(output.model_dump(mode="json"))):
            raise ValueError("Host structural output changed its qualified owner projection")
        return {}
    from pipeline.research.guide_delivery import history_original_records, original_delivery_receipt

    if isinstance(producer, ExtractedCorrectionOutputProducerV1):
        extraction = read_model(producer.extraction, roots, FailedCorrectionExtractionV1)
        _, origin, action, history = _authenticated_action(extraction.phase, extraction.operation_id,
            roots=roots, page_id=page_id, terminal="submit_guide_draft", native_origins=native_origins)
        request = origin.read(f"model-operations/{extraction.operation_id}/codex-request.json")[1]
        response = origin.read(f"model-operations/{extraction.operation_id}/codex-response-receipt.json")[1]
        records = history_original_records(history)
        if (extraction.request != request or extraction.response_receipt != response
                or extraction.prefix_history_sha256 != digest(history)
                or extraction.original_delivery_sha256 != digest(original_delivery_receipt(records))
                or extraction.candidate_payload_sha256 != digest(action["arguments"])
                or extraction.output_sha256 != digest(output.model_dump(mode="json"))
                or producer.output_sha256 != extraction.output_sha256):
            raise ValueError("Failed-native extraction changed its native prefix, candidate or output")
        return records
    root, origin, action, history = _authenticated_action(producer.phase, producer.operation_id,
        roots=roots, page_id=page_id, terminal="submit_guide_correction", native_origins=native_origins)
    phase_value = root.read(producer.phase.path, manifested=True)[0]
    if isinstance(producer, NativeCorrectionOutputProducerV1):
        from pipeline.research.guide_correction_inputs import _completed_phase
        from pipeline.research.guide_owner_inputs import verify_native_producer

        phase = _completed_phase(root, producer.phase.path, origin=origin if origin is not root else None)
        verify_native_producer(origin, phase)
        if (phase.artifact["header"]["schema_version"] != "CorrectionOutputV1.v1"
                or phase.artifact["header"]["model_operation_id"] != producer.operation_id
                or phase.artifact["payload"] != output.model_dump(mode="json")):
            raise ValueError("Completed targeted phase changed its actual partial-output contract")
    elif "header" in phase_value:
        raise ValueError("A failed targeted producer cannot impersonate a completed phase")
    records = history_original_records(history)
    if (action["arguments"] != output.model_dump(mode="json")
            or producer.payload_sha256 != digest(output.model_dump(mode="json"))
            or producer.delivery_sha256 != digest(original_delivery_receipt(records))):
        raise ValueError("Correction partial output differs from its actual native producer/delivery")
    return records


def _structural_owner_ids(owner: Any) -> set[str]:
    return referenced_evidence(owner.entries.map_resolutions, owner.entries.story_decisions,
                               owner.selection_proposal, owner.selection)


AUTHORING_APPROVAL_ARCHIVE_POLICY = "scoped_exact_authoring_approval_archive.v1"


def archive_targeted_authoring_approval(run: Any, request: Any, *, roots: Mapping[str, Any]) -> None:
    """Retain only the exact authorization bytes actually admitted for this run."""
    from pathlib import Path

    from pipeline.research.archive_read_context import archive_read_bytes
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV3,
        verify_artifact_binding,
    )
    from pipeline.research.guide_owner_inputs import owner_producer_binding

    if not isinstance(request, GuideCorrectionRequestV3):
        return
    original = request.authoring_approval
    verify_artifact_binding(original, roots)
    raw = archive_read_bytes(Path(roots[original.root_id]) / original.path)
    relative = "correction/authoring-approval/" + original.raw_sha256 + ".json"
    run.save_exact(relative, raw)
    archived = owner_producer_binding(run, relative)
    if (archived.raw_sha256, archived.canonical_payload_sha256, archived.json_member) != (
            original.raw_sha256, original.canonical_payload_sha256, original.json_member):
        raise ValueError("Archived authoring approval differs from its actual admitted binding")
    run.save("correction/authoring-approval-archive.json", {
        "schema_version": AUTHORING_APPROVAL_ARCHIVE_POLICY,
        "request_sha256": digest(request.model_dump(mode="json")),
        "original_approval": original.model_dump(mode="json"),
        "archived_approval": archived.model_dump(mode="json")})


def verify_targeted_authoring_approval(request: Any, *, request_binding: Any,
                                      roots: Mapping[str, Any]) -> None:
    """Resolve this request's manifested exact copy; never union root aliases."""
    from pipeline.research.guide_correction_contracts import (
        GuideArtifactBinding,
        verify_artifact_binding,
    )
    from pipeline.research.guide_correction_inputs import _Root

    root = _Root(request_binding.root_id, roots[request_binding.root_id])
    policy = root.manifest.get("frozen", {}).get("guide_authoring_approval_archive_policy")
    if policy is None:
        # Historical receipts retain their original policy and need their actual
        # external proof; a new sidecar cannot manufacture missing old authority.
        verify_artifact_binding(request.authoring_approval, roots)
        return
    if policy != AUTHORING_APPROVAL_ARCHIVE_POLICY:
        raise ValueError("Unknown authoring approval archive policy")
    wrapper = root.read("correction/authoring-approval-archive.json", manifested=True)[0]
    original = request.authoring_approval
    archived = GuideArtifactBinding.model_validate(wrapper["archived_approval"])
    if (wrapper.get("schema_version") != policy
            or wrapper.get("request_sha256") != digest(request.model_dump(mode="json"))
            or wrapper.get("original_approval") != original.model_dump(mode="json")
            or archived.root_id != request_binding.root_id
            or archived.path != "correction/authoring-approval/" + original.raw_sha256 + ".json"
            or (archived.raw_sha256, archived.canonical_payload_sha256, archived.json_member) != (
                original.raw_sha256, original.canonical_payload_sha256, original.json_member)
            or root.read(archived.path, manifested=True)[1] != archived):
        raise ValueError("Authoring approval archive changed its request or original binding")
    verify_artifact_binding(archived, roots)


def verified_targeted_receipt(receipt: GuideCorrectionAuthoringReceiptV2, *, roots: Mapping[str, Any],
                              page_id: str, native_origins: Mapping[str, str] | None = None,
                              historical_inventory: VerifiedHistoricalReceiptInventory | None = None,
                              ) -> tuple[Any, Any, CorrectionOutputV1, dict[str, dict[str, Any]]]:
    """Verify exact producer/inventory now; full domain assembly is replayed below."""
    from pipeline.research.guide_authoring_artifacts import read_model
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV3,
        parse_correction_request_json,
        verify_artifact_binding,
    )
    from pipeline.research.guide_correction_output import (
        EffectiveLinkDerivationV1,
        GuideStructuralDeltaV2,
    )
    from pipeline.research.guide_delivery import (
        original_delivery_receipt,
    )
    from pipeline.research.runtime import canonical_bytes

    if historical_inventory is not None:
        historical_inventory.validate(roots=roots)
        if historical_inventory.operation != receipt or historical_inventory.envelope.predecessor != receipt.predecessor:
            raise ValueError("Targeted operation lacks its exact historical envelope")
    else:
        predecessor = verify_artifact_binding(receipt.predecessor, roots).value
        if predecessor.get("schema_version") not in {"guide_protected_authoring.v1", "guide_protected_authoring.v2"}:
            raise ValueError("Targeted operation requires its exact protected predecessor recipe")
        prior_bound = read_model(GuideArtifactBinding.model_validate(predecessor["bound_prose"]), roots, BoundAuthorProse)
        if receipt.original_bound_prose_sha256 != prior_bound.bound_prose_sha256:
            raise ValueError("Targeted WORKING inputs require their historical qualification envelope")
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(receipt.request, roots).value))
    if not isinstance(request, GuideCorrectionRequestV3) or request.page_id != page_id:
        raise ValueError("Targeted authoring requires its exact approved V3 request")
    verify_targeted_authoring_approval(request, request_binding=receipt.request, roots=roots)
    policy_hash = digest(request.authoring_policy.model_dump(mode="json"))
    delta = read_model(receipt.structural_delta, roots, GuideStructuralDeltaV2)
    output = read_model(receipt.partial_output, roots, CorrectionOutputV1)
    if (receipt.policy_sha256 != policy_hash or delta.policy_sha256 != policy_hash
            or output.structural_delta_sha256 != digest(delta.model_dump(mode="json"))
            or output.prior_draft_sha256 != delta.prior_draft_sha256
            or receipt.original_draft_payload_sha256 != delta.prior_draft_sha256
            or receipt.original_selection_sha256 != delta.parent_selection_sha256
            or receipt.successor_selection_sha256 != delta.successor_selection_sha256):
        raise ValueError("Targeted receipt changed its request, frozen allowance or output")
    records = authenticate_targeted_output(receipt.producer, output, roots=roots, page_id=page_id,
                                           native_origins=native_origins)
    if (receipt.fresh_evidence_ids != sorted(records)
            or receipt.fresh_delivery_sha256 != digest(original_delivery_receipt(records))
            or referenced_evidence(output) - records.keys()):
        raise ValueError("Targeted receipt widened its actual fresh-only source delivery")
    if isinstance(receipt.producer, HostStructuralCorrectionProducerV1):
        if (receipt.producer.owner_state != receipt.owner_state
                or receipt.producer.selection_proposal != receipt.selection_proposal
                or not delta.edits or delta.gap_allowances
                or any(edit.action == "added" or edit.allowed_authored_suffixes for edit in delta.edits)
                or receipt.writer_phases != 0 or receipt.writing_calls != 0 or receipt.writer_operation_id is not None):
            raise ValueError("Host structural revalidation acquired authored or warning work")
    elif receipt.structural_owner_evidence_ids:
        raise ValueError("Native partial/extracted output cannot borrow structural-only source authority")
    if isinstance(receipt.producer, ExtractedCorrectionOutputProducerV1):
        extraction = read_model(receipt.producer.extraction, roots, FailedCorrectionExtractionV1)
        selected = request.failed_authoring_candidate
        if (selected is None or extraction.phase != selected.phase or extraction.operation_id != selected.operation_id
                or extraction.candidate_payload_sha256 != selected.candidate_payload_sha256
                or extraction.policy_sha256 != policy_hash
                or extraction.structural_delta_sha256 != digest(delta.model_dump(mode="json"))):
            raise ValueError("Extraction no longer identifies the request's actual failed candidate")
    effective = read_model(receipt.effective_link_derivation, roots, EffectiveLinkDerivationV1)
    links = verify_artifact_binding(receipt.effective_lore_links, roots).value
    if (effective.successor_bound_prose_sha256 != receipt.successor_bound_prose_sha256
            or effective.effective_proposals_sha256 != digest(links)):
        raise ValueError("Targeted receipt changed its effective-link derivation")
    for reference in (receipt.predecessor, receipt.owner_state, receipt.selection, receipt.selection_proposal,
                       receipt.plan_proposal, receipt.prepared_plan):
        verify_artifact_binding(reference, roots)
    if isinstance(receipt, GuideCorrectionAuthoringReceiptV4):
        from pipeline.research.guide_decision_context import entry_question_state
        from pipeline.research.guide_owner_inputs import parse_owner_input_state

        predecessor = verify_artifact_binding(receipt.predecessor, roots).value
        prior_value = verify_artifact_binding(GuideArtifactBinding.model_validate(predecessor["plan_proposal"]), roots).value
        prior_proposal = PlanProposal.model_validate(prior_value.get("payload", prior_value))
        owner_state = parse_owner_input_state(verify_artifact_binding(receipt.owner_state, roots).value)
        returned = verify_dependent_planning_return(receipt.dependent_planning, request,
            prior_proposal=prior_proposal, current_questions=entry_question_state(owner_state.entries).effective_questions,
            roots=roots, native_origins=native_origins)
        actual_value = verify_artifact_binding(receipt.plan_proposal, roots).value
        if returned.model_dump(mode="json") != actual_value.get("payload", actual_value):
            raise ValueError("Targeted receipt does not bind its actual dependent planning producer")
    return request, delta, output, records


def retained_effective_link_derivation(protected: Any, roots: Mapping[str, Any]) -> Any:
    from pipeline.research.guide_authoring_artifacts import (
        GuideAuthoringArtifactsV1,
        HostCompositionProducerV1,
        HostCompositionProducerWeb,
        read_model,
    )
    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_correction_output import EffectiveLinkDerivationV1

    authored_ref = getattr(protected.recipe, "authoring_output", None)
    if authored_ref is not None:
        authored = read_model(authored_ref, roots, GuideAuthoringArtifactsV1)
        if authored.effective_links is not None:
            value = verify_artifact_binding(authored.effective_links, roots).value
            if value.get("schema_version") == "effective_link_derivation.v1":
                return EffectiveLinkDerivationV1.model_validate(value)
    if (authored_ref is not None and isinstance(authored.producer, (HostCompositionProducerV1, HostCompositionProducerWeb))
            and protected.recipe.authoring_receipt == authored.producer.composition_receipt):
        # Normal component assembly is not a structural correction receipt.
        # Its native repair, if present, remains the protected repair argument.
        return None
    if protected.recipe.authoring_receipt is None:
        return None
    value = verify_artifact_binding(protected.recipe.authoring_receipt, roots).value
    receipt = parse_correction_authoring_receipt(value)
    if isinstance(receipt, GuideCorrectionAuthoringReceiptV3):
        receipt = resolve_historical_correction_receipt(receipt, roots=roots).operation
    if isinstance(receipt, GuideCorrectionAuthoringReceiptV2):
        return read_model(receipt.effective_link_derivation, roots, EffectiveLinkDerivationV1)
    return receipt if receipt.binding_only_revalidation or receipt.schema_version == "cast_role_authoring_receipt.v1" else None


def replay_targeted_correction(receipt: GuideCorrectionAuthoringReceiptV2, *, prior: Any, owner: Any,
                                plan: PreparedGuidePlan, bound: BoundAuthorProse, prepared: PreparedDraft,
                                roots: Mapping[str, Any], library: Any,
                                qualification: Any = None,
                                historical_inventory: VerifiedHistoricalReceiptInventory | None = None,
                                ) -> tuple[Any, dict[str, dict[str, Any]]]:
    """Repeat the same narrow assembly without writing into an archived run."""
    from pipeline.research.guide_authoring import writer_packet_projection
    from pipeline.research.guide_authoring_artifacts import read_model
    from pipeline.research.guide_correction_assembly import (
        HOST_STRUCTURAL_SOURCE_POLICY,
        assemble_correction_output,
    )
    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_decision_context import entry_question_state
    from pipeline.research.guide_delivery import (
        merge_original_records,
        packet_original_records,
        validate_original_records,
    )
    from pipeline.research.guide_owner_inputs import owner_state, parse_owner_input_state

    prior.validate(library=library)
    prior_bound, prior_prepared = prior.bound_prose, prior.prepared_draft
    retained_derivation = retained_effective_link_derivation(prior, roots)
    if qualification is not None or historical_inventory is not None:
        if qualification is None or historical_inventory is None or qualification.historical is not prior:
            raise ValueError("Historical targeted replay needs both exact sealed qualification and envelope")
        require_current_receipt_qualification(historical_inventory, qualification, roots=roots, library=library)
        prior_bound, prior_prepared = qualification.working_bound, qualification.working_prepared
        retained_derivation = qualification.working_effective_derivation
    request, delta, output, records = verified_targeted_receipt(receipt, roots=roots,
        page_id=owner.basis.metadata.id, native_origins=owner.provenance.native_origins if owner.provenance else {},
        historical_inventory=historical_inventory)
    if bound.source_packet.get("targeted_correction", {}).get("request_sha256") != digest(request.model_dump(mode="json")):
        raise ValueError("Targeted assembly lost its exact issued request binding")
    state = parse_owner_input_state(verify_artifact_binding(receipt.owner_state, roots).value)
    if (state.selection != owner.selection or state.selection_proposal != owner.selection_proposal
            or owner_state(state.entries) != owner_state(owner.entries)
            or state.producers.selection_proposal != receipt.selection_proposal
            or verify_artifact_binding(receipt.selection, roots).value != owner.selection.model_dump(mode="json")
            or receipt.retained_evidence_ids != sorted(prior_bound.offered_evidence_ids)
            or receipt.original_bound_prose_sha256 != prior_bound.bound_prose_sha256
            or receipt.original_plan_sha256 != prior.prepared_plan.plan_sha256
            or receipt.retained_plan_proposal_sha256 != digest(prior.plan_proposal.model_dump(mode="json"))):
        raise ValueError("Targeted replay changed its exact owning or protected predecessor state")
    validate_original_records(library, records)
    if isinstance(receipt.producer, ExtractedCorrectionOutputProducerV1):
        extracted, proof, _ = _extract_failed_correction_candidate(request.failed_authoring_candidate,
            request=request, policy=request.authoring_policy, delta=delta, prior_draft=prior.raw_draft,
            selection=owner.selection, plan=plan, packet=bound.source_packet, roots=roots)
        if extracted != output or proof != read_model(receipt.producer.extraction, roots, FailedCorrectionExtractionV1):
            raise ValueError("Failed native extraction does not reproduce its permitted records")
    elif not isinstance(receipt.producer, HostStructuralCorrectionProducerV1):
        producer = receipt.producer
        _, _, _, history = _authenticated_action(producer.phase, producer.operation_id, roots=roots,
            page_id=request.page_id, terminal="submit_guide_correction",
            native_origins=owner.provenance.native_origins if owner.provenance else {})
        base_path = producer.phase.path.removesuffix("-failed.json") if isinstance(producer, FailedNativeCorrectionOutputProducerV1) else producer.phase.path.removesuffix(".json")
        projected, _ = writer_packet_projection(bound.source_packet, library=library, audit_path=base_path + "-metadata-audit.json")
        if json.loads(history[0]["content"]) != projected:
            raise ValueError("Targeted assembly context differs from its actual native request")
    if isinstance(receipt.producer, HostStructuralCorrectionProducerV1):
        if (receipt.structural_owner_evidence_ids != sorted(_structural_owner_ids(owner))
                or set(receipt.structural_owner_evidence_ids) - owner.authorized_original_ids):
            raise ValueError("Host structural projection changed its qualified owner source partition")
    result = assemble_correction_output(output, policy=request.authoring_policy, delta=delta,
        prior_bound=prior_bound, prior_prepared=prior_prepared,
        retained_link_repair=prior.retained_link_repair,
        retained_link_derivation=retained_derivation,
        parent_selection=prior.selection, selection=owner.selection, prepared_plan=plan,
        owner_questions=entry_question_state(owner.entries).effective_questions,
        parent_entries=prior.owner_inputs.entries, entries=owner.entries, library=library,
        fresh_offered_evidence_ids=set(records), retained_authorized_evidence_ids=(
            set(receipt.retained_evidence_ids) | set(receipt.structural_owner_evidence_ids)),
        lore_targets=bound.lore_targets, source_packet=bound.source_packet,
        host_source_records=(merge_original_records(owner.source_records, packet_original_records(prior_bound.source_packet))
            if isinstance(receipt.producer, HostStructuralCorrectionProducerV1)
            and bound.source_packet.get("host_structural_source_closure", {}).get("policy") == HOST_STRUCTURAL_SOURCE_POLICY
            else None))
    if (result.bound != bound or result.prepared != prepared
            or digest(result.draft.model_dump(mode="json")) != receipt.successor_draft_sha256
            or digest(result.prepared.model_dump(mode="json")) != receipt.prepared_draft_sha256
            or result.prepared.page_sha256 != receipt.page_sha256
            or result.effective_link_derivation != read_model(receipt.effective_link_derivation, roots,
                type(result.effective_link_derivation))
            or [row.model_dump(mode="json") for row in result.effective_lore_links]
                != verify_artifact_binding(receipt.effective_lore_links, roots).value):
        raise ValueError("Targeted correction assembly or effective links do not reproduce")
    return result, records


def _extract_failed_correction_candidate(selector: Any, *, request: Any, policy: TargetedAuthoringPolicyV2,
                                     delta: Any, prior_draft: AuthorDraftPayload, selection: GuideSelection,
                                     plan: PreparedGuidePlan, packet: dict[str, Any], roots: Mapping[str, Any]
                                     ) -> tuple[CorrectionOutputV1, FailedCorrectionExtractionV1, dict[str, dict[str, Any]]]:
    from pipeline.research.guide_correction_assembly import extract_correction_output
    from pipeline.research.guide_delivery import history_original_records, original_delivery_receipt

    _, origin, action, history = _authenticated_action(selector.phase, selector.operation_id,
        roots=roots, page_id=request.page_id, terminal="submit_guide_draft")
    candidate = AuthorDraftPayload.model_validate(action["arguments"])
    if digest(candidate.model_dump(mode="json")) != selector.candidate_payload_sha256:
        raise ValueError("Saved correction candidate changed its exact declared payload")
    original_packet = json.loads(history[0]["content"])
    expected = {"guide_selection": selection.model_dump(mode="json"), "prepared_plan": plan.model_dump(mode="json"),
        "prior_manuscript": prior_draft.page.model_dump(mode="json"),
        "prior_field_evidence": [row.model_dump(mode="json") for row in prior_draft.field_evidence],
        "prior_link_proposals": [row.model_dump(mode="json") for row in prior_draft.lore_links],
        "prior_writer_gaps": [row.model_dump(mode="json") for row in prior_draft.writer_gaps],
        **{key: packet[key] for key in ("brief", "independent_boundary", "writer_context", "publication_scope") if key in packet}}
    if any(original_packet.get(key) != value for key, value in expected.items()):
        raise ValueError("Saved correction candidate has stale selected inputs or owning question versions")
    old_delta = original_packet.get("structural_correction", {})
    if any(old_delta.get(key) != value for key, value in {
            "prior_draft_sha256": delta.prior_draft_sha256,
            "parent_selection_sha256": delta.parent_selection_sha256,
            "successor_selection_sha256": delta.successor_selection_sha256}.items()):
        raise ValueError("Saved correction candidate changed its protected structural frame")
    output = extract_correction_output(candidate, prior_draft=prior_draft, delta=delta)
    records = history_original_records(history)
    extraction = FailedCorrectionExtractionV1(phase=selector.phase, operation_id=selector.operation_id,
        request=origin.read(f"model-operations/{selector.operation_id}/codex-request.json")[1],
        response_receipt=origin.read(f"model-operations/{selector.operation_id}/codex-response-receipt.json")[1],
        prefix_history_sha256=digest(history), original_delivery_sha256=digest(original_delivery_receipt(records)),
        candidate_payload_sha256=selector.candidate_payload_sha256, policy_sha256=digest(policy.model_dump(mode="json")),
        structural_delta_sha256=digest(delta.model_dump(mode="json")), output_sha256=digest(output.model_dump(mode="json")))
    return output, extraction, records


def extract_failed_correction_output(run: Any, selector: Any, **kwargs: Any
                                     ) -> tuple[CorrectionOutputV1, ExtractedCorrectionOutputProducerV1, dict[str, dict[str, Any]]]:
    from pipeline.research.guide_authoring_artifacts import save_record

    output, extraction, records = _extract_failed_correction_candidate(selector, **kwargs)
    reference = save_record(run, extraction, category="failed-native-extractions", page_id=kwargs["request"].page_id)
    return output, ExtractedCorrectionOutputProducerV1(extraction=reference,
        output_sha256=digest(output.model_dump(mode="json"))), records


def write_targeted_author_draft(run: Any, *, request: Any, protected_authoring: Any, basis: Any,
                                owner_inputs: Any, selection: GuideSelection, plan: PreparedGuidePlan,
                                edits: Collection[AuthorizedCardEdit], packet: dict[str, Any],
                                lore_targets: list[ApprovedLoreTarget], max_turns: int,
                                retained_link_derivation: Any = None,
                                qualification: Any = None,
                                dependent_planning: DependentPlanningReturn | None = None,
                                name: str = "guide-correction-targeted-0") -> CorrectionAuthoringResult:
    from pipeline.research.guide_authoring import POLICY, writer_packet_projection
    from pipeline.research.guide_authoring_artifacts import artifact_roots, save_record
    from pipeline.research.guide_correction_assembly import (
        assemble_correction_output,
        freeze_structural_delta,
    )
    from pipeline.research.guide_decision_context import entry_question_state
    from pipeline.research.guide_delivery import (
        merge_original_records,
        original_delivery_receipt,
        packet_original_records,
        phase_original_records,
    )
    from pipeline.research.guide_owner_inputs import (
        owner_producer_binding,
        parse_owner_input_state,
        persist_current_owner_inputs,
    )
    from pipeline.research.guide_research import guide_publication_scope_packet
    from pipeline.research.guide_workflow import (
        validate_authoring_owner_inputs,
        writer_assignment_packet,
    )
    from pipeline.research.guide_writer_context import build_writer_assignment

    setattr(run, "guide_output_stage", "targeted_allowance")
    protected_authoring.validate(library=run.library)
    prior_bound, prior_prepared = protected_authoring.bound_prose, protected_authoring.prepared_draft
    if qualification is not None:
        qualification.validate(library=run.library)
        if qualification.historical is not protected_authoring:
            raise ValueError("Targeted operation changed its qualified historical predecessor")
        prior_bound, prior_prepared = qualification.working_bound, qualification.working_prepared
        retained_link_derivation = qualification.working_effective_derivation
    authority = validate_authoring_owner_inputs(owner_inputs, basis, selection, library=run.library, extra_packet=packet)
    policy = request.authoring_policy
    questions = entry_question_state(owner_inputs.entries).effective_questions
    delta = freeze_structural_delta(policy=policy, prior_draft=protected_authoring.raw_draft,
        parent_selection=protected_authoring.selection, selection=selection, edits=edits,
        owner_questions=questions, parent_entries=protected_authoring.owner_inputs.entries, entries=owner_inputs.entries)
    delta_ref = save_record(run, delta, category="structural-allowances", page_id=selection.page_id)
    predecessor = save_record(run, protected_authoring.recipe, category="protected-authoring", page_id=selection.page_id)
    run.save(f"editorial/{selection.page_id}/prepared-guide-plan.json", plan.model_dump(mode="json"))
    state_path = persist_current_owner_inputs(run, owner_inputs, depiction_key=plan.plan.depiction_key)
    state_ref = owner_producer_binding(run, state_path)
    roots = artifact_roots(run, owner_inputs)
    state = parse_owner_input_state(json.loads((run.directory / state_path).read_bytes()))
    if state.producers.selection_proposal is None:
        raise ValueError("Targeted authoring lacks its actual selection producer")
    assignment = build_writer_assignment(basis, selection, owner_inputs.entries, owner_inputs.selection_proposal,
        plan_proposal=(dependent_planning.proposal if dependent_planning is not None else protected_authoring.plan_proposal), prepared_plan=plan, publication_scope={
            **basis.source_packet.get("publication_scope", {}),
            **guide_publication_scope_packet(basis, offered_evidence_ids=authority)})
    prior_links = (prior_prepared.link_assembly.assembled_proposals if prior_prepared.link_assembly else ())
    required = (set(assignment.required_original_ids) | referenced_evidence(protected_authoring.raw_draft, prior_links)
                | referenced_evidence(prior_bound.lore_targets))
    old_originals = {}
    if qualification is not None:
        # Catalog pruning never trims the old literal source closure.
        old_originals = packet_original_records(protected_authoring.bound_prose.source_packet)
        required |= set(protected_authoring.bound_prose.offered_evidence_ids) | set(old_originals)
    from pipeline.research.guide_owner_inputs import handoff_sources

    projected_packet, lore_targets = writer_assignment_packet(assignment, library=run.library,
        original_sources=handoff_sources(owner_inputs, merge_original_records(old_originals, packet_original_records(packet)), required,
            max_chars=run.config.editorial_input_target, max_records=1024, library=run.library))
    targets = {target.id: target.model_copy(deep=True) for target in prior_bound.lore_targets}
    historical_targets = {target.id: target for target in protected_authoring.bound_prose.lore_targets}
    target_ids_by_uri = {target.wiki_url: target.id for target in targets.values()}
    for target in lore_targets:
        historical_target = historical_targets.get(target.id)
        if historical_target is not None and historical_target.wiki_url != target.wiki_url:
            raise ValueError("A current destination cannot recycle an excluded historical target ID")
        retained = targets.get(target.id)
        if retained is not None and retained.wiki_url != target.wiki_url:
            raise ValueError("Current target conflicts with a retained effective-link identity")
        if retained is None and target.wiki_url in target_ids_by_uri:
            # Literal identity only: keep the old producer's ID for this exact
            # URI. This does not infer an alias or rewrite a repaired target.
            retained = targets[target_ids_by_uri[target.wiki_url]]
        if retained is not None:
            target = retained.model_copy(update={
                "evidence_ids": list(dict.fromkeys([*retained.evidence_ids, *target.evidence_ids])),
                "labels": list(dict.fromkeys([*retained.labels, *target.labels]))}, deep=True)
        targets[target.id] = target
        target_ids_by_uri[target.wiki_url] = target.id
    lore_targets = list(targets.values())
    projected_packet["approved_lore_targets"] = [target.model_dump(mode="json") for target in lore_targets]
    prior = protected_authoring.raw_draft
    body = {**projected_packet, "guide_selection": selection.model_dump(mode="json"),
        "prepared_plan": plan.model_dump(mode="json"), "prior_manuscript": prior.page.model_dump(mode="json"),
        "prior_field_evidence": [row.model_dump(mode="json") for row in prior.field_evidence],
        "prior_link_proposals": [row.model_dump(mode="json") for row in prior.lore_links],
        "prior_writer_gaps": [row.model_dump(mode="json") for row in prior.writer_gaps],
        "targeted_correction": {"policy": policy.model_dump(mode="json"), "allowance": delta.model_dump(mode="json"),
                                "request_sha256": digest(request.model_dump(mode="json")),
                                "structural_delta_sha256": digest(delta.model_dump(mode="json"))}}
    retained_ids = set(prior_bound.offered_evidence_ids)
    structural_owner_ids: set[str] = set()
    host_source_records = None
    def assemble(output: CorrectionOutputV1, fresh: Collection[str]) -> Any:
        return assemble_correction_output(output, policy=policy, delta=delta,
            prior_bound=prior_bound, prior_prepared=prior_prepared,
            retained_link_repair=protected_authoring.retained_link_repair,
            retained_link_derivation=retained_link_derivation,
            parent_selection=protected_authoring.selection, selection=selection, prepared_plan=plan,
            owner_questions=questions, parent_entries=protected_authoring.owner_inputs.entries,
            entries=owner_inputs.entries, library=run.library,
            fresh_offered_evidence_ids=fresh, retained_authorized_evidence_ids=retained_ids | structural_owner_ids,
            lore_targets=lore_targets, source_packet=body, host_source_records=host_source_records)

    producer: TargetedOutputProducer
    phase = None
    if request.failed_authoring_candidate is not None:
        setattr(run, "guide_output_stage", "failed_candidate_extraction")
        try:
            output, producer, records = extract_failed_correction_output(run, request.failed_authoring_candidate,
                request=request, policy=policy, delta=delta, prior_draft=prior, selection=selection,
                plan=plan, packet=body, roots=roots)
            assembled = assemble(output, set(records))
        except ValueError as error:
            # A declared zero-writer extraction never silently dispatches a
            # fresh writer. A separately reviewed retry may omit the selector.
            run.save("correction/extraction-stop.json", {"candidate": request.failed_authoring_candidate.model_dump(mode="json"),
                "reason": str(error), "old_failure_preserved": True, "new_native_answer": False})
            raise
    elif not delta.gap_allowances and not any(edit.action == "added" or edit.allowed_authored_suffixes for edit in delta.edits):
        setattr(run, "guide_output_stage", "host_structural_revalidation")
        structural_owner_ids = _structural_owner_ids(owner_inputs)
        if structural_owner_ids - owner_inputs.authorized_original_ids:
            raise ValueError("Structural projection lacks its actual qualified owner originals")
        from pipeline.research.guide_correction_assembly import HOST_STRUCTURAL_SOURCE_POLICY

        host_source_records = merge_original_records(owner_inputs.source_records,
            packet_original_records(prior_bound.source_packet))
        body["host_structural_source_closure"] = {"policy": HOST_STRUCTURAL_SOURCE_POLICY}
        output = CorrectionOutputV1(prior_draft_sha256=delta.prior_draft_sha256,
            structural_delta_sha256=digest(delta.model_dump(mode="json")), card_outputs=[], gap_updates=[])
        records = {}
        producer = HostStructuralCorrectionProducerV1(owner_state=state_ref,
            selection_proposal=state.producers.selection_proposal, output_sha256=digest(output.model_dump(mode="json")))
        assembled = assemble(output, set())
    else:
        setattr(run, "guide_output_stage", "targeted_writer")
        audit_path = f"editorial/{selection.page_id}/{name}-metadata-audit.json"
        wire_packet, audit = writer_packet_projection(body, library=run.library, audit_path=audit_path)
        run.save(audit_path, audit)
        safe_attempts: list[tuple[str, CorrectionOutputV1]] = []
        def validate(payload: Any, ids: set[str]) -> None:
            candidate = CorrectionOutputV1.model_validate(payload.model_dump(mode="json"))
            result = assemble(candidate, ids)
            if result.prepared.status == "links_pending":
                counted = getattr(getattr(run, "state", None), "data", {}).get("counted_operations", {}).get(selection.page_id + "-writer", [])
                if counted:
                    safe_attempts.append((counted[-1], candidate))
                raise ValueError("Targeted new links remain invalid: " + "; ".join(result.prepared.gaps))
        remaining = run.remaining_before_phase(selection.page_id + "-writer", selection.page_id + "-" + name)
        if min(remaining, max_turns) < 1:
            raise ResearchRuntimeError("Writer allowance exhausted before targeted correction")
        try:
            phase = run.phase(selection.page_id, name, selection.page_id + "-writer", CorrectionOutputV1,
                POLICY + TARGETED_WRITE_INSTRUCTION, wire_packet, terminal="submit_guide_correction",
                max_turns=min(remaining, max_turns), source_tools=False, semantic_validator=validate)
        except ResearchRuntimeError:
            if not safe_attempts:
                raise
            operation, output = safe_attempts[-1]
            failed_ref = owner_producer_binding(run, f"editorial/{selection.page_id}/{name}-failed.json")
            _, _, action, history = _authenticated_action(failed_ref, operation, roots=roots,
                page_id=selection.page_id, terminal="submit_guide_correction")
            if action["arguments"] != output.model_dump(mode="json"):
                raise ValueError("Safely bound failed candidate changed its declared native operation")
            from pipeline.research.guide_delivery import history_original_records

            records = history_original_records(history)
            producer = FailedNativeCorrectionOutputProducerV1(phase=failed_ref, operation_id=operation,
                payload_sha256=digest(output.model_dump(mode="json")),
                delivery_sha256=digest(original_delivery_receipt(records)))
            assembled = assemble(output, set(records))
        else:
            records = phase_original_records(phase)
            output = CorrectionOutputV1.model_validate(phase.payload.model_dump(mode="json"))
            assembled = assemble(output, set(records))
            producer = NativeCorrectionOutputProducerV1(phase=owner_producer_binding(run, phase.artifact_path),
                operation_id=phase.operation_id, payload_sha256=digest(output.model_dump(mode="json")),
                delivery_sha256=digest(original_delivery_receipt(records)))
    authenticate_targeted_output(producer, output, roots=roots, page_id=selection.page_id)
    output_ref = save_record(run, output, category="partial-corrections", page_id=selection.page_id)
    links_ref = save_record(run, assembled.effective_link_derivation, category="effective-link-derivations", page_id=selection.page_id)
    links_path = "correction/effective-link-proposals.json"
    run.save(links_path, [row.model_dump(mode="json") for row in assembled.effective_lore_links])
    receipt_type = GuideCorrectionAuthoringReceiptV4 if dependent_planning is not None else GuideCorrectionAuthoringReceiptV2
    receipt = receipt_type(request=owner_producer_binding(run, "correction/request.json"),
        predecessor=predecessor, owner_state=state_ref, selection=owner_producer_binding(run, f"editorial/{selection.page_id}/guide-selection.json"),
        selection_proposal=state.producers.selection_proposal,
        plan_proposal=(dependent_planning.producer if dependent_planning is not None else protected_authoring.recipe.plan_proposal),
        prepared_plan=owner_producer_binding(run, f"editorial/{selection.page_id}/prepared-guide-plan.json"),
        policy_sha256=digest(policy.model_dump(mode="json")), structural_delta=delta_ref, partial_output=output_ref,
        producer=producer, fresh_evidence_ids=sorted(records), retained_evidence_ids=sorted(retained_ids),
        structural_owner_evidence_ids=sorted(structural_owner_ids),
        fresh_delivery_sha256=digest(original_delivery_receipt(records)), effective_link_derivation=links_ref,
        effective_lore_links=owner_producer_binding(run, links_path), original_draft_payload_sha256=digest(prior.model_dump(mode="json")),
        original_bound_prose_sha256=prior_bound.bound_prose_sha256,
        original_selection_sha256=digest(protected_authoring.selection.model_dump(mode="json")),
        original_plan_sha256=protected_authoring.prepared_plan.plan_sha256,
        retained_plan_proposal_sha256=digest(protected_authoring.plan_proposal.model_dump(mode="json")),
        successor_draft_sha256=digest(assembled.draft.model_dump(mode="json")),
        successor_bound_prose_sha256=assembled.bound.bound_prose_sha256, successor_selection_sha256=assembled.bound.selection_sha256,
        successor_plan_sha256=plan.plan_sha256,
        prepared_draft_sha256=digest(assembled.prepared.model_dump(mode="json")), page_sha256=assembled.prepared.page_sha256,
        links_status="pending" if assembled.prepared.status == "links_pending" else "compiled",
        writing_calls=0 if isinstance(producer, (ExtractedCorrectionOutputProducerV1, HostStructuralCorrectionProducerV1)) else None,
        writer_phases=0 if isinstance(producer, (ExtractedCorrectionOutputProducerV1, HostStructuralCorrectionProducerV1)) else 1,
        **({"dependent_planning": dependent_planning.receipt} if dependent_planning is not None else {}),
        writer_operation_id=(None if isinstance(producer, HostStructuralCorrectionProducerV1) else
            request.failed_authoring_candidate.operation_id if isinstance(producer, ExtractedCorrectionOutputProducerV1)
            else producer.operation_id))
    return CorrectionAuthoringResult(plan, assembled.bound, assembled.prepared, receipt,
        targeted_producer=producer, original_records=records)
