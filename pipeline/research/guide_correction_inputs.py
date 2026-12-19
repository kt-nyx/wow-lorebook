"""Import verified parent data into an external immutable correction source seed.

Old executions are evidence, never child runtime state. Only selected supported
manifests and their exact source/delivery/provider relationships are admitted.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import TypeAdapter

from pipeline.contracts.guide_v2 import InstanceGuideV2
from pipeline.evaluation.source_headers import resolve_phase_documents
from pipeline.evaluation.store import create_only
from pipeline.research.archive_read_context import (
    VerifiedArchiveReadContext,
    active_archive_read_context,
    archive_glob,
    archive_identity_path,
    archive_is_file,
    archive_physical_path,
    archive_read_bytes,
    require_archive_read_page,
    require_archive_read_scratch,
    require_live_archive_access,
    validate_archive_root_alias,
)
from pipeline.research.capture_library import CaptureBinding, CaptureLibrary, reader_view_digest
from pipeline.research.captures import CaptureStore, SourceView
from pipeline.research.guide_authoring import (
    AuthorDraftPayload,
    BoundAuthorProse,
    GuideSelection,
    LinkRepairPayload,
    PlanProposal,
    PreparedDraft,
    PreparedGuidePlan,
    _source_snapshot,
    _validate_bound,
    finalize_guide_plan,
)
from pipeline.research.guide_cast import (
    CastResearchPayload,
    RankOnlyCoverageProposal,
    finalize_cast_research,
)
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    GuideCorrectionInputRole,
    GuideCorrectionRequest,
    GuideCorrectionSnapshot,
    GuideCorrectionSourceBindings,
    InputRole,
    parse_correction_request_json,
    verify_artifact_binding,
)
from pipeline.research.guide_entries import (
    EntryMapPayload,
    EntryMapProposal,
    EntrySourcePayload,
    GuideEntries,
    RosterFloorPayload,
    SelectionProposal,
    finalize_roster_floor,
    finalize_selection,
    resolve_child_metadata,
)
from pipeline.research.guide_inventory import finalize_inventory
from pipeline.research.guide_models import (
    GuideBoundaryCheckPayload,
    GuideResearchPayload,
    validate_question_continuity,
)
from pipeline.research.guide_provider_reuse import (
    RetainedProviderArchive,
    RetainedProviderIndex,
    RetainedSourceAction,
)
from pipeline.research.guide_research import (
    GuideBasis,
    _basis_blockers,
    _validate_reconciliation,
    select_guide_sources,
)
from pipeline.research.guide_review import GuideSourceReview
from pipeline.research.guide_selection_corrections import RankApprovalDelivery
from pipeline.research.guide_stories import (
    QuestObservation,
    StoryDecisionPayload,
    StoryEntry,
    StoryGroup,
    entry_access_quest,
    entry_dependency_quests,
    selected_offer_variant,
)
from pipeline.research.guide_workflow import guide_page_metadata
from pipeline.research.historical_verification import historical_verification_operation
from pipeline.research.inputs import CaptureResearchInput, RequestedCapturePage, _copy_view
from pipeline.research.models import Question
from pipeline.research.packets import referenced_evidence
from pipeline.research.projection import PageMetadata
from pipeline.research.registry import EntityRegistry
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import _offered, _source_result
from pipeline.research.wire import expand_source_records

if TYPE_CHECKING:
    from pipeline.research.guide_correction_runtime import QualifiedImplementationRetest
    from pipeline.research.guide_owner_inputs import (
        GuideOwnerInputBundle,
        OwnerProviderArchive,
        OwnerRankDerivation,
        VerifiedCurrentManuscriptQualification,
        VerifiedGuideOwnerInputs,
        VerifiedProtectedAuthoringInputs,
    )


class ParentInputProblem(ValueError):
    pass


class _ConfinedCaptureStore(CaptureStore):
    def __init__(self, root: Path) -> None:
        super().__init__(archive_physical_path(root))

    def _path(self, kind: str, digest: str, suffix: str) -> Path:
        selected = super()._path(kind, digest, suffix).resolve()
        if not selected.is_relative_to(self.root.resolve()):
            raise ParentInputProblem("parent_capture_object_path_escape")
        if active_archive_read_context() is not None:
            archive_read_bytes(selected)
        return archive_physical_path(selected)


class _Root:
    def __init__(self, root_id: str, path: Path) -> None:
        self.root_id, self.path = root_id, archive_identity_path(Path(path))
        manifest_name = "run-manifest.json" if archive_is_file(self.path / "run-manifest.json") else "checkpoint-manifest.json"
        self.refs: dict[str, GuideArtifactBinding] = {}
        self.manifest, self.manifest_binding = self.read(manifest_name)
        schema = self.manifest.get("schema_version")
        if schema == "research_run.v1":
            self.files = self.manifest["artifacts"]
            if digest(self.manifest["frozen"]) != self.manifest["frozen_digest"]:
                raise ParentInputProblem("parent_manifest_frozen_mismatch")
        elif schema in {"saved_pilot22_checkpoint_diagnostic.v2", "saved_pilot27_data_extension.v3"}:
            self.files = self.manifest["files"]
        else:
            raise ParentInputProblem("parent_input_schema_unsupported")
        for relative, expected in self.files.items():
            if self.bytes(relative)[1] != expected:
                raise ParentInputProblem("parent_manifest_file_hash_mismatch")

    def bytes(self, path: str) -> tuple[bytes, str]:
        # Reuse the central lexical binding rule before filesystem resolution.
        GuideArtifactBinding(root_id=self.root_id, path=path, raw_sha256="0" * 64, canonical_payload_sha256=None)
        validate_archive_root_alias(self.root_id, self.path)
        selected = archive_identity_path(self.path / path)
        if not selected.is_relative_to(self.path):
            raise ParentInputProblem("parent_artifact_path_escape")
        raw = archive_read_bytes(selected)
        return raw, sha256(raw).hexdigest()

    @property
    def identity_path(self) -> Path:
        return self.path

    @property
    def physical_path(self) -> Path:
        return archive_physical_path(self.path)

    def read(self, path: str, *, manifested: bool = False, member: str | None = None) -> tuple[Any, GuideArtifactBinding]:
        raw, raw_hash = self.bytes(path)
        if manifested and self.files.get(path) != raw_hash:
            raise ParentInputProblem("parent_artifact_unmanifested_or_changed")
        value = json.loads(raw)
        selected = value if member is None else value[member]
        ref = GuideArtifactBinding(root_id=self.root_id, path=path, raw_sha256=raw_hash,
            canonical_payload_sha256=digest(selected), json_member=member)
        self.refs[path] = ref
        return selected, ref


@dataclass(frozen=True)
class _Phase:
    root: _Root
    path: str
    artifact: dict[str, Any]
    packet: dict[str, Any]
    delivered: frozenset[str]
    delivered_history: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class LoadedCorrectionInputs:
    parent_root: Path
    parent_run_id: str
    parent_manifest: GuideArtifactBinding
    page_id: str
    depiction_key: str
    artifact_roots: dict[str, Path]
    artifact_roles: tuple[GuideCorrectionInputRole, ...]
    source_seed_path: Path
    source_bindings: GuideCorrectionSourceBindings
    library: CaptureLibrary
    basis: GuideBasis
    entries: GuideEntries
    cast_proposal: CastResearchPayload | None
    child_guides: tuple[PageMetadata, ...]
    selection: GuideSelection | None
    selection_proposal: SelectionProposal | None
    original_selection_payload: dict[str, Any] | None
    plan_proposal: PlanProposal | None
    prepared_plan: PreparedGuidePlan | None
    raw_draft: AuthorDraftPayload | None
    original_draft_payload: dict[str, Any] | None
    bound_prose: BoundAuthorProse | None
    prepared_draft: PreparedDraft | None
    raw_review: dict[str, Any] | None
    source_review: GuideSourceReview | None
    review_packet: dict[str, Any] | None
    rank_delivery: RankApprovalDelivery | None
    map_proposals: dict[str, EntryMapProposal]
    provider_index: RetainedProviderIndex
    registry_state: dict[str, Any]
    import_sha256: str
    campaign_id: str
    phase_packets: dict[str, dict[str, Any]]
    retained_link_repair: LinkRepairPayload | None
    owner_inputs: VerifiedGuideOwnerInputs | None = None
    protected_authoring: VerifiedProtectedAuthoringInputs | None = None
    authoring_artifacts: Any = None
    authoring_reference: GuideArtifactBinding | None = None
    current_manuscript_qualification: VerifiedCurrentManuscriptQualification | None = None
    accepted_component_normalization: dict[str, Any] | None = None

    def correction_snapshot(self, owner: Literal["entries", "selection", "planning", "public_selection", "prose", "caption"], *, campaign_id: str,
                            campaign_max_calls: int, campaign_max_tokens: int,
                            include_entry_coverage: bool = False, component_work_scope: Any = None) -> GuideCorrectionSnapshot:
        if campaign_id != self.campaign_id:
            raise ParentInputProblem("parent_campaign_identity_mismatch")
        if owner == "caption":
            from pipeline.research.guide_authoring_artifacts import (
                GuideAuthoringArtifactsV2,
                read_model,
            )
            from pipeline.research.guide_caption import PreparedCaption, caption_body_display_view
            from pipeline.research.guide_owner_inputs import owner_state

            if self.protected_authoring is None or not isinstance(self.authoring_artifacts, GuideAuthoringArtifactsV2):
                raise ParentInputProblem("caption_return_requires_exact_composed_parent")
            protected = self.protected_authoring
            protected.validate(library=self.library)
            baseline = self.correction_snapshot("selection", campaign_id=campaign_id,
                campaign_max_calls=campaign_max_calls, campaign_max_tokens=campaign_max_tokens)
            records = dict(baseline.record_hashes)
            records.pop((self.page_id, "retained_author_payload"), None)
            prepared_caption = read_model(self.authoring_artifacts.producer.prepared_caption,
                self.artifact_roots, PreparedCaption)
            body_page = caption_body_display_view(protected.prepared_draft.page)
            records.update({(self.page_id, "entries"): digest(owner_state(self.entries)),
                (self.page_id, "selection"): digest(self.selection.model_dump(mode="json")),
                (self.page_id, "selection_proposal"): digest(self.selection_proposal.model_dump(mode="json")),
                (self.page_id, "plan_proposal"): digest(protected.plan_proposal.model_dump(mode="json")),
                (self.page_id, "prepared_plan"): digest(protected.prepared_plan.model_dump(mode="json")),
                (self.page_id, "body_component"): self.authoring_artifacts.producer.prepared_body.canonical_payload_sha256,
                (self.page_id, "body_page"): digest(body_page),
                (self.page_id, "caption"): digest(prepared_caption.model_dump(mode="json"))})
            return replace(baseline, record_hashes=records,
                required_preserved_records=frozenset(records.keys() - {(self.page_id, "caption")}),
                decision_context=None)
        from pipeline.research.guide_correction_contracts import CastRoleReturnScope
        if owner == "entries" and isinstance(component_work_scope, CastRoleReturnScope):
            from pipeline.research.guide_cast_role_return import (
                role_preserved_records,
                role_state_sha256,
            )

            if self.protected_authoring is None or self.entries.cast is None:
                raise ParentInputProblem("cast_role_requires_exact_protected_instance")
            baseline = self.correction_snapshot("selection", campaign_id=campaign_id,
                campaign_max_calls=campaign_max_calls, campaign_max_tokens=campaign_max_tokens)
            records = dict(baseline.record_hashes)
            preserved = role_preserved_records(self.entries, self.selection, self.raw_draft,
                self.plan_proposal, self.prepared_plan, component_work_scope.actor_role_revisions)
            records.update({(self.page_id, "retained_author_payload" if key == "raw_author_payload" else key): value
                for key, value in preserved.items()})
            actors = {actor.id: actor for actor in self.entries.cast.actors}
            if set(component_work_scope.actor_role_revisions) - actors.keys():
                raise ParentInputProblem("cast_role_actor_not_in_accepted_cast")
            records.update({(key, "roles"): role_state_sha256(actors[key])
                for key in component_work_scope.actor_role_revisions})
            mutable = {(key, "roles") for key in component_work_scope.actor_role_revisions}
            return replace(baseline, record_hashes=records,
                required_preserved_records=frozenset(records.keys() - mutable), decision_context=None)
        from pipeline.research.guide_correction_contracts import OwnerProseReturnScope
        if owner == "prose" and isinstance(component_work_scope, OwnerProseReturnScope):
            from pipeline.research.guide_authoring import authored_fields
            from pipeline.research.guide_owner_inputs import (
                owner_state,
                qualified_loaded_review_inputs,
            )
            from pipeline.research.guide_retained_authoring import planning_context

            checkpoint = qualified_loaded_review_inputs(self)
            fields = authored_fields(checkpoint.raw_author_payload.page)
            if set(component_work_scope.body_fields) - fields.keys():
                raise ParentInputProblem("owner_prose_target_not_in_accepted_manuscript")
            baseline = self.correction_snapshot("selection", campaign_id=campaign_id,
                campaign_max_calls=campaign_max_calls, campaign_max_tokens=campaign_max_tokens)
            records = dict(baseline.record_hashes)
            records.update({(self.page_id, "entries"): digest(owner_state(self.entries)),
                (self.page_id, "selection"): digest(self.selection.model_dump(mode="json")),
                (self.page_id, "plan_proposal"): digest(self.plan_proposal.model_dump(mode="json")),
                (self.page_id, "prepared_plan"): digest(self.prepared_plan.model_dump(mode="json")),
                (self.page_id, "public_selection"): planning_context(checkpoint.planning_inputs, library=self.library).identity_sha256})
            records.update({(path, "prose"): digest(text) for path, text in fields.items()})
            mutable = {(path, "prose") for path in component_work_scope.body_fields}
            return replace(baseline, record_hashes=records,
                required_preserved_records=frozenset(records.keys() - mutable), decision_context=None)
        if owner == "prose":
            from pipeline.research.guide_authoring import authored_fields
            from pipeline.research.guide_owner_inputs import owner_state

            scope, checkpoint, _ = prose_correction_checkpoint(self)
            baseline = self.correction_snapshot("selection", campaign_id=campaign_id,
                campaign_max_calls=campaign_max_calls, campaign_max_tokens=campaign_max_tokens)
            records = dict(baseline.record_hashes)
            records.update({(self.page_id, "entries"): digest(owner_state(self.entries)),
                (self.page_id, "selection"): digest(self.selection.model_dump(mode="json")),
                (self.page_id, "plan_proposal"): digest(self.plan_proposal.model_dump(mode="json")),
                (self.page_id, "prepared_plan"): digest(self.prepared_plan.model_dump(mode="json")),
                (self.page_id, "public_selection"): digest(checkpoint.planning_inputs.public_selection_receipt.model_dump(mode="json"))})
            records.update({(path, "prose"): digest(text) for path, text in authored_fields(checkpoint.raw_author_payload.page).items()})
            mutable = {(path, "prose") for path in scope.body_fields}
            return replace(baseline, record_hashes=records, required_preserved_records=frozenset(records.keys() - mutable),
                decision_context=None, prose_scope=scope)
        from pipeline.research.guide_correction_contracts import (
            PublicAssessmentReturnScope,
            PublicSelectionReturnScope,
        )
        if owner == "public_selection" and isinstance(component_work_scope, (PublicSelectionReturnScope, PublicAssessmentReturnScope)):
            from pipeline.research.guide_owner_inputs import owner_state

            prewriting_public_reassessment_checkpoint(self, _allow_rejected_meanings=True)
            baseline = self.correction_snapshot("selection", campaign_id=campaign_id,
                campaign_max_calls=campaign_max_calls, campaign_max_tokens=campaign_max_tokens, include_entry_coverage=True)
            records = dict(baseline.record_hashes)
            records.update({(self.page_id, "entries"): digest(owner_state(self.entries)),
                (self.page_id, "selection"): digest(self.selection.model_dump(mode="json")),
                (self.page_id, "selection_proposal"): digest(self.selection_proposal.model_dump(mode="json")),
                (self.page_id, "public_selection"): digest({"assignment": component_work_scope.assignment_identity_sha256,
                    "proposal": component_work_scope.prior_proposal.raw_sha256,
                    "assessment": component_work_scope.prior_assessment.raw_sha256})})
            return replace(baseline, record_hashes=records,
                required_preserved_records=frozenset(records.keys() - {(self.page_id, "public_selection")}),
                decision_context=None)
        if owner in {"planning", "public_selection"}:
            from pipeline.research.guide_owner_inputs import owner_state

            scope = (prewriting_planning_checkpoint(self)[0] if owner == "planning"
                else prewriting_public_reassessment_checkpoint(self)[0])
            baseline = self.correction_snapshot("selection", campaign_id=campaign_id,
                campaign_max_calls=campaign_max_calls, campaign_max_tokens=campaign_max_tokens)
            records = dict(baseline.record_hashes)
            records.update({(self.page_id, "entries"): digest(owner_state(self.entries)),
                (self.page_id, "selection"): digest(self.selection.model_dump(mode="json")),
                (self.page_id, "selection_proposal"): digest(self.selection_proposal.model_dump(mode="json"))})
            if owner == "public_selection":
                return replace(baseline, record_hashes=records, required_preserved_records=frozenset(records),
                    decision_context=None, public_reassessment=scope)
            records[self.page_id, "public_selection"] = scope.public_selection.canonical_payload_sha256
            for field_name in ("plan_proposal", "prepared_plan"):
                value = getattr(self, field_name)
                if value is not None:
                    records[self.page_id, field_name] = digest(value.model_dump(mode="json"))
            mutable = {(self.page_id, "plan_proposal"), (self.page_id, "prepared_plan")}
            return replace(baseline, record_hashes=records,
                required_preserved_records=frozenset(records.keys() - mutable),
                decision_context=None, planning_scope=scope)
        records: dict[tuple[str, str], str] = {}
        if owner == "entries" and (self.entries.story_decisions is not None or self.entries.cast is not None):
            from pipeline.research.guide_correction_entries import entry_owner_records

            records.update(entry_owner_records(self.entries, page_id=self.page_id, include_coverage=include_entry_coverage))
        elif self.selection_proposal is not None:
            for coverage in self.selection_proposal.coverage:
                records[coverage.section, "coverage"] = digest(coverage.model_dump(mode="json"))
            records[self.page_id, "characters"] = digest([x.model_dump(mode="json") for x in self.selection_proposal.characters])
        protected_draft = self.raw_draft or (self.protected_authoring.raw_draft if self.protected_authoring else None)
        if protected_draft is not None:
            records[self.page_id, "retained_author_payload"] = digest(protected_draft.model_dump(mode="json"))
        records[self.page_id, "basis_semantics"] = digest({"research": self.basis.research.model_dump(mode="json"),
                                                          "boundary": self.basis.boundary.model_dump(mode="json")})
        if self.entries.cast is not None and owner != "entries":
            records[self.page_id, "cast"] = digest(self.entries.cast.model_dump(mode="json"))
        from pipeline.research.guide_decision_context import build_decision_context

        decision = build_decision_context(self, owner)
        questions = {version.key: version.question_sha256 for version in decision.context.owner_question_versions}
        question_objects = decision.owner_questions
        for question in question_objects:
            if owner == "selection":
                records[question.key, "question"] = questions[question.key]
            else:
                records[question.key, "question_semantics"] = digest({"key": question.key, "question": question.question,
                    "affected_keys": question.affected_keys, "material": question.material})
        qualified = frozenset(eid for eid in self.entries.offered_evidence_ids | self.basis.offered_evidence_ids
            if self.library.pointer_for(eid) is not None and self.library.record(eid).get("pointer_status") == "resolved"
            and self.library.record(eid).get("source_provenance") != "legacy_derived_parser_observation")
        protected = frozenset(key for key in records if key[1] in {"group_semantics", "pair_decisions", "research_notes",
            "retained_author_payload", "basis_semantics", "cast", "question", "question_semantics", "characters"})
        protected_page = self.prepared_draft or (self.protected_authoring.prepared_draft if self.protected_authoring else None)
        return GuideCorrectionSnapshot(self.parent_run_id, self.parent_manifest, self.parent_run_id,
            self.parent_manifest, campaign_id, campaign_max_calls, campaign_max_tokens, self.page_id,
            self.depiction_key, protected_page.page_sha256 if protected_page else None,
            self.artifact_roles, self.source_bindings, qualified, questions, records, protected, decision.context)


def prewriting_planning_checkpoint(inputs: LoadedCorrectionInputs) -> tuple[Any, Any]:
    """Qualify one exact stopped planner and accepted public selection, not old prose."""
    from pipeline.research.guide_correction_contracts import GuidePlanningCorrectionScope
    from pipeline.research.guide_delivery import (
        history_original_records,
        original_delivery_receipt,
        validate_original_records,
    )
    from pipeline.research.guide_owner_inputs import (
        authenticated_native_action,
        qualified_loaded_planning_inputs,
    )
    from pipeline.research.guide_public_selection_io import (
        PublicSelectionProducerReceipt,
        qualify_public_selection,
    )
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    owner = inputs.owner_inputs
    if owner is None or owner.selection != inputs.selection or owner.selection_proposal is None:
        raise ParentInputProblem("planning_correction_selected_owner_missing")
    owner.validate()
    root = _Root(inputs.parent_manifest.root_id, inputs.parent_root)
    if root.read("runtime-state.json")[0].get("state") not in {"complete", "incomplete", "preview_ready", "superseded"}:
        raise ParentInputProblem("planning_correction_parent_not_terminal")
    relative = f"editorial/{inputs.page_id}/"
    if any(value is not None for value in (inputs.raw_draft, inputs.bound_prose, inputs.prepared_draft, inputs.protected_authoring)):
        raise ParentInputProblem("planning_correction_cannot_discard_authoring")
    for path in root.files:
        if path.startswith(relative) and path.endswith(".json"):
            value, _ = root.read(path, manifested=True)
            if isinstance(value, dict) and (value.get("header", {}).get("schema_version") in {
                    "CaptionResult.v1", "GuideBodyDraftPayload.v1", "AuthorDraft.v1"}
                    or value.get("schema_version") in {"guide_authoring_artifacts.v1", "guide_authoring_artifacts.v2",
                        "prepared_caption.v1", "prepared_guide_body.v1"}):
                raise ParentInputProblem("planning_correction_cannot_discard_authoring")
    raw_public, public_ref = root.read(relative + "guide-public-selection-producers.json", manifested=True)
    receipt = PublicSelectionProducerReceipt.model_validate(raw_public)
    basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=inputs.library, offered_evidence_ids=set(owner.authorized_original_ids),
        entries=owner.entries, selection=owner.selection)
    public = qualify_public_selection(receipt, owner=owner, basis=basis, selection=owner.selection,
        library=inputs.library, roots=inputs.artifact_roots,
        native_origins=owner.provenance.native_origins if owner.provenance else {})
    if inputs.plan_proposal is not None or inputs.prepared_plan is not None:
        planning = qualified_loaded_planning_inputs(inputs)
        if not planning.plan.gaps:
            raise ParentInputProblem("planning_correction_requires_failed_or_unready_plan")
        return GuidePlanningCorrectionScope(public_selection=public_ref, plan_proposal=planning.producer,
            prepared_plan=planning.prepared_plan_binding, failed_plan=None), public
    if relative + "guide-plan-0-failed.json" not in root.files:
        raise ParentInputProblem("planning_correction_failed_checkpoint_missing")
    failed, failed_ref = root.read(relative + "guide-plan-0-failed.json", manifested=True)
    packet = failed["phase_packet"]
    if (failed.get("frozen_digest") != root.manifest["frozen_digest"]
            or failed.get("input_digest") != digest({"packet": packet, "prior_history": None,
                "authorized_registry_corrections": None})
            or failed.get("terminal") != "submit_guide_plan" or failed.get("stop_kind") != "phase_allowance"
            or packet.get("guide_selection") != owner.selection.model_dump(mode="json")
            or packet.get("public_selection_producers") != raw_public or not failed.get("last_terminal")):
        raise ParentInputProblem("planning_correction_failed_boundary_changed")
    terminal = failed["last_terminal"]
    action, _ = authenticated_native_action(root, terminal["operation_id"], failed["history"])
    records = history_original_records(failed["history"])
    validate_original_records(inputs.library, records)
    if (action.get("name") != failed["terminal"] or action.get("arguments") != terminal["arguments"]
            or failed.get("original_delivery") != original_delivery_receipt(records)):
        raise ParentInputProblem("planning_correction_failed_native_action_changed")
    return GuidePlanningCorrectionScope(public_selection=public_ref, plan_proposal=None,
        prepared_plan=None, failed_plan=failed_ref), public


def prewriting_public_reassessment_checkpoint(inputs: LoadedCorrectionInputs, *,
        _allow_rejected_meanings: bool = False) -> tuple[Any, Any, Any]:
    """Qualify the unchanged last native proposal, never its previous verdict as advice."""
    from pipeline.research.guide_correction_contracts import GuidePublicReassessmentScope
    from pipeline.research.guide_public_selection import MATERIAL_OBJECTION_INSTRUCTION
    from pipeline.research.guide_public_selection_io import (
        _public_selection_review_phases,
        public_selection_assignment_from_owner,
        public_selection_context_from_owner,
    )
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    owner = inputs.owner_inputs
    if (owner is None or any(value is not None for value in (
            inputs.raw_draft, inputs.bound_prose, inputs.prepared_draft, inputs.protected_authoring))
            or _allow_rejected_meanings and (inputs.plan_proposal is not None or inputs.prepared_plan is not None)):
        raise ParentInputProblem("public_reassessment_cannot_discard_accepted_downstream")
    owner.validate()
    root = _Root(inputs.parent_manifest.root_id, inputs.parent_root)
    state = root.read("runtime-state.json")[0]
    if state.get("state") not in {"complete", "incomplete", "preview_ready", "superseded"}:
        raise ParentInputProblem("public_reassessment_parent_not_terminal")
    if not owner.selection.inventory_complete or owner.selection.inventory_gaps:
        raise ParentInputProblem("public_reassessment_functional_inventory_incomplete")
    relative = f"editorial/{inputs.page_id}/"
    forbidden = {"GuidePlanProposalV2.v1", "PlanProposal.v1", "CaptionResult.v1", "GuideBodyDraftPayload.v1",
        "AuthorDraft.v1", "GuideSourceReview.v1", "GuideReaderReview.v1"}
    pairs = []
    allowed = {relative + "guide-public-selection" + suffix + tail for suffix in ("", "-revision-1")
        for tail in (".json", "-check.json")}
    for path in root.files:
        if not path.startswith(relative) or not path.endswith(".json"):
            continue
        value, binding = root.read(path, manifested=True)
        if not isinstance(value, dict):
            continue
        schema = value.get("header", {}).get("schema_version")
        if schema in forbidden or value.get("schema_version") in {"guide_public_selection.v1",
                "guide_public_selection_producers.v1", "prepared_guide_plan.v1", "prepared_caption.v1",
                "prepared_guide_body.v1", "guide_authoring_artifacts.v1", "guide_authoring_artifacts.v2"}:
            raise ParentInputProblem("public_reassessment_cannot_discard_accepted_downstream")
        if schema in {"PublicSelectionProposal.v1", "PublicSelectionAssessment.v1"}:
            if path not in allowed:
                raise ParentInputProblem("public_reassessment_unrecognized_prior_pair")
            pairs.append(binding)
    prefix = "guide-public-selection-revision-1" if relative + "guide-public-selection-revision-1-check.json" in root.files else "guide-public-selection"
    refs = tuple(root.read(relative + prefix + suffix, manifested=True)[1] for suffix in (".json", "-check.json"))
    if not pairs or len(pairs) not in {2, 4}:
        raise ParentInputProblem("public_reassessment_exact_prior_pair_missing")
    basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=inputs.library, offered_evidence_ids=set(owner.authorized_original_ids),
        entries=owner.entries, selection=owner.selection)
    assignment = public_selection_assignment_from_owner(owner, basis=basis, selection=owner.selection, library=inputs.library)
    context = public_selection_context_from_owner(owner, selection=owner.selection)
    proposer, assessor = _public_selection_review_phases(*refs, assignment=assignment, library=inputs.library,
        roots=inputs.artifact_roots, native_origins=owner.provenance.native_origins,
        current_selection_context=context)
    check = assessor.artifact["payload"]
    if (proposer.packet.get("current_selection_context") != context or check["disposition"] != "revise"
            or not check["source_authorities_compatible"] or assignment.remaining_dependencies
            or any(row.essential for row in assignment.remaining_omissions)
            or any(row.material and row.disposition == "unresolved" for row in
                [*assignment.original_brief.constraints, *assignment.original_boundary.constraints])
            or any(not row["opening_safe"] or (not _allow_rejected_meanings and not row["source_supported"])
                or (_allow_rejected_meanings and not row["context_and_qualification_preserved"])
                for row in check["decisions"])):
        raise ParentInputProblem("public_reassessment_requires_supported_safe_compatible_editorial_revise")
    scope = GuidePublicReassessmentScope(prior_proposal=refs[0], prior_assessment=refs[1],
        current_context_sha256=digest(context), materiality_policy_sha256=digest(MATERIAL_OBJECTION_INSTRUCTION),
        absolute_deadline_unix=float(state["deadline"]))
    return scope, assignment, proposer


def prose_correction_checkpoint(inputs: LoadedCorrectionInputs) -> tuple[Any, Any, Any]:
    """Use only concrete material rewrite findings from the actual source review."""
    from pipeline.research.guide_authoring_artifacts import GuideAuthoringArtifactsV2
    from pipeline.research.guide_correction_contracts import GuideProseCorrectionScope
    from pipeline.research.guide_owner_inputs import qualified_loaded_review_inputs
    from pipeline.research.guide_prose_repair import prose_revision_fields, prose_revision_findings

    root = _Root(inputs.parent_manifest.root_id, inputs.parent_root)
    if root.read("runtime-state.json")[0].get("state") not in {"complete", "incomplete", "preview_ready", "superseded"}:
        raise ParentInputProblem("prose_correction_parent_not_terminal")
    if (not isinstance(inputs.authoring_artifacts, GuideAuthoringArtifactsV2) or inputs.authoring_reference is None
            or inputs.source_review is None or inputs.raw_review is None):
        raise ParentInputProblem("prose_correction_reviewed_composition_missing")
    checkpoint = qualified_loaded_review_inputs(inputs)
    findings, _, gaps = prose_revision_findings(draft=checkpoint.raw_author_payload,
        plan=checkpoint.planning_inputs.plan, prepared_draft=checkpoint.prepared_draft,
        findings=[row for row in inputs.source_review.findings if row.severity == "material" and row.requested_action == "rewrite"],
        reader_reviews=(), review_views=())
    fields = prose_revision_fields(draft=checkpoint.raw_author_payload, plan=checkpoint.planning_inputs.plan,
        prepared_draft=checkpoint.prepared_draft, findings=findings, reader_reviews=(), review_views=())
    if gaps or not fields or "/at_a_glance/text" in fields:
        raise ParentInputProblem("prose_correction_requires_material_existing_body_rewrite")
    reviews = [ref for role in inputs.artifact_roles if role.role == "review" for ref in role.artifacts
        if verify_artifact_binding(ref, inputs.artifact_roots).value == inputs.raw_review]
    if len(reviews) != 1:
        raise ParentInputProblem("prose_correction_exact_review_binding_missing")
    return GuideProseCorrectionScope(authoring=inputs.authoring_reference, review=reviews[0],
        body_fields=tuple(sorted(fields)), finding_keys=tuple(sorted(row.key for row in findings))), checkpoint, findings


def _rows(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        if "documents" in value and isinstance(value["documents"], list) and all("contexts" in doc for doc in value["documents"]):
            return expand_source_records(value)
        if {"evidence_id", "document_id", "text"}.issubset(value):
            return [value]
        return [row for child in value.values() for row in _rows(child)]
    if isinstance(value, list):
        return [row for child in value for row in _rows(child)]
    return []


def _restore_records(library: CaptureLibrary, rows: list[dict[str, Any]]) -> None:
    with library.store.verification_batch():
        _restore_record_batch(library, rows)


def _restore_record_batch(library: CaptureLibrary, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        document = row.get("document_id")
        if not library.has_document(document):
            raise ParentInputProblem("parent_record_outside_admitted_view")
        eid = row["evidence_id"]
        if eid not in library._records:
            historical = None
            views = getattr(library, "_retained_reader_views", {})
            for reader_digest, view in views.items():
                if row.get("context_handle") and row.get("pointer_status") == "context_only":
                    identity = {"reader_view": reader_digest, "context": row["context_handle"],
                                "start": row["start"], "text": row["text"]}
                else:
                    coordinate = ("field:" + row["field_id"] if row.get("field_id") is not None
                                  else "block:" + str(row.get("block_index")))
                    identity = {"reader_view": reader_digest, "doc": document, "coordinate": coordinate,
                                "start": row.get("start"), "end": row.get("end")}
                if "ev-" + digest(identity)[:12] == eid:
                    if library._capture_digests[document] not in view.capture_digests:
                        raise ParentInputProblem("parent_issue_context_does_not_own_capture")
                    if historical is not None:
                        raise ParentInputProblem("parent_issue_context_ambiguous")
                    historical = reader_digest, view
            selection = "field:" + row["field_id"] if row.get("field_id") is not None else row.get("block_id")
            if selection is None and row.get("block_index") is not None:
                selection = "block:" + str(row["block_index"])
            original_context = library.view_digest, library.source_view, library.source_view_ref
            if historical is not None:
                library.view_digest, library.source_view = historical
                library.source_view_ref = historical[1].digest
            try:
                if selection is None or type(row.get("start")) is not int or type(row.get("end")) is not int:
                    if row.get("pointer_status") == "context_only" and row.get("context_handle"):
                        library.read_context(row["context_handle"], start=row.get("start", 0), max_chars=len(row["text"]))
                    else:
                        raise ParentInputProblem("parent_record_coordinate_unavailable")
                else:
                    library.read(document, selection=selection, start=row["start"], max_chars=row["end"] - row["start"])
            finally:
                library.view_digest, library.source_view, library.source_view_ref = original_context
        current = library.record(eid)
        if current["document_id"] != document or current["text"] != row["text"]:
            raise ParentInputProblem("parent_original_read_identity_mismatch")
        for key in ("kind", "pointer_status", "source_provenance", "field_id", "block_index", "start", "end",
                    "headings", "heading_ids", "phase", "context_spans", "context_handles", "field_group", "field_name"):
            if key in row and row[key] != current.get(key):
                raise ParentInputProblem("parent_original_read_scope_mismatch:" + key)
        if row.get("pointer"):
            from pipeline.contracts.models import SourcePointer

            pointer = SourcePointer.model_validate(row["pointer"])
            if library.pointer_for(eid) != pointer:
                raise ParentInputProblem("parent_original_pointer_mismatch")


def _completed_phase(root: _Root, path: str, *, origin: _Root | None = None) -> _Phase:
    artifact, _ = root.read(path, manifested=True)
    if not {"history", "payload", "header"}.issubset(artifact):
        raise ParentInputProblem("parent_completed_phase_missing")
    if artifact.get("schema_version") == "owned_phase_result.v1":
        from pipeline.research.guide_owned_handoff import verify_owned_phase_result

        originals, history = verify_owned_phase_result(origin or root, artifact)
        return _Phase(root, path, artifact, artifact["phase_packet"], frozenset(originals), tuple(history))
    if artifact.get("schema_version") == "repaired_guide_research.v2":
        from pipeline.research.guide_delivery import ORIGINAL_DELIVERY_POLICY
        from pipeline.research.guide_owner_inputs import verify_effective_research_producer

        policy = root.manifest.get("frozen", {}).get("guide_original_delivery_policy")
        if policy not in {None, ORIGINAL_DELIVERY_POLICY} or (policy is not None and "original_delivery" not in artifact):
            raise ParentInputProblem("parent_effective_research_delivery_policy_mismatch")
        originals, history = verify_effective_research_producer(origin or root, artifact)
        return _Phase(root, path, artifact, artifact["phase_packet"],
            frozenset(originals if "original_delivery" in artifact else artifact["offered_evidence_ids"]), tuple(history))
    packet = json.loads(artifact["history"][0]["content"])
    if artifact["header"]["input_hashes"]["packet"] != digest({"packet": packet, "prior_history": None, "authorized_registry_corrections": None}):
        raise ParentInputProblem("parent_phase_packet_mismatch")
    authority = origin or root
    operation = artifact["header"]["model_operation_id"]
    from pipeline.evaluation.importers import _request_delivery

    status, history = _request_delivery(cast(Any, authority), artifact)
    if status != "verified_request_prefix":
        raise ParentInputProblem("parent_native_delivery_unverified:" + operation)
    delivered = _offered(packet)[0]
    for message in history:
        if message.get("type") == "function_call_output":
            delivered |= _offered(json.loads(message["output"]))[0]
    if delivered != set(artifact["offered_evidence_ids"]):
        raise ParentInputProblem("parent_phase_offered_set_mismatch")
    from pipeline.research.guide_delivery import (
        ORIGINAL_DELIVERY_POLICY,
        history_original_records,
        original_delivery_receipt,
    )

    policy = root.manifest.get("frozen", {}).get("guide_original_delivery_policy")
    if policy not in {None, ORIGINAL_DELIVERY_POLICY}:
        raise ParentInputProblem("parent_original_delivery_policy_unsupported")
    originals = history_original_records(history) if "original_delivery" in artifact else None
    if originals is not None:
        if artifact["original_delivery"] != original_delivery_receipt(originals):
            raise ParentInputProblem("parent_original_delivery_receipt_mismatch")
    elif policy is not None:
        raise ParentInputProblem("parent_original_delivery_receipt_missing")
    semantic_delivery = set(originals) if originals is not None else delivered
    return _Phase(root, path, artifact, packet, frozenset(semantic_delivery), tuple(history))


def _journal(root: _Root, phase: _Phase, action: dict[str, Any], *, origin: _Root | None = None,
             prefix: str = "sources/results/", delivery_prefix: str = "") -> tuple[dict[str, Any], Any, dict[str, Any]]:
    operation = action["operation_id"]
    receipt, reference = root.read(prefix + operation + ".json")
    if (receipt.get("status") != "completed" or receipt["request"]["name"] != action["name"]
            or receipt["request"]["arguments"] != action["arguments"]
            or receipt["fingerprint"] != digest(receipt["request"])
            or receipt["result_hash"] != digest(receipt["result"])
            or receipt["effects_hash"] != digest({key: receipt[key] for key in ("after_view", "issued_records", "candidates", "registry_state")})):
        raise ParentInputProblem("parent_source_action_mismatch")
    result = _source_result(receipt["result"]) if "units" in receipt["result"] else receipt["result"]
    provenance: dict[str, Any] = {"journal": reference.model_dump(mode="json"), "phase": phase.path}
    if action.get("delivery_path"):
        relative = delivery_prefix + action["delivery_path"]
        selected = root
        if not archive_is_file(root.path / relative):
            if origin is None:
                raise ParentInputProblem("parent_input_missing_delivery_authority")
            selected, relative = origin, action["delivery_path"]
        delivery, ref = selected.read(relative, manifested=True)
        if delivery["helper_result_digest"] != digest(result) or delivery["delivered_result_digest"] != digest(delivery["delivered_result"]):
            raise ParentInputProblem("parent_source_delivery_mismatch")
        result = delivery["delivered_result"]
        provenance["delivery"] = ref.model_dump(mode="json")
    elif not action.get("offered", True):
        result = {"status": "not_delivered"}
    if action.get("offered", True):
        calls = {}
        outputs = {}
        for message in phase.delivered_history:
            if message.get("type") == "function_call":
                arguments = message.get("arguments")
                arguments = json.loads(arguments) if isinstance(arguments, str) else arguments
                calls[message["call_id"]] = (message.get("name"), arguments)
            elif message.get("type") == "function_call_output":
                value = message.get("output")
                outputs[message["call_id"]] = json.loads(value) if isinstance(value, str) else value
        if not any(identity == (action["name"], action["arguments"]) and outputs.get(call_id) == result
                   for call_id, identity in calls.items()):
            if phase.artifact.get("schema_version") != "repaired_guide_research.v2":
                raise ParentInputProblem("parent_source_result_not_actually_delivered")
            from pipeline.research.guide_owner_inputs import authenticated_native_action

            authority = origin or root
            failed = authority.read(phase.artifact["failed_artifact"], manifested=True)[0]
            if (digest(failed) != phase.artifact["failed_sha256"]
                    or phase.artifact["source_reads"] != failed["source_reads"] or action not in failed["source_reads"]):
                raise ParentInputProblem("parent_effective_source_tail_lineage_mismatch")
            parent_operation, separator, source_index = operation.rpartition("-source-")
            if not separator or not source_index.isdigit():
                raise ParentInputProblem("parent_effective_source_tail_operation_invalid")
            native, prefix_history = authenticated_native_action(authority, parent_operation, failed["history"])
            full_history = failed["history"]
            if (native.get("name") != action["name"] or native.get("arguments") != action["arguments"]
                    or len(full_history) <= len(prefix_history)):
                raise ParentInputProblem("parent_effective_source_tail_native_cause_mismatch")
            cause = full_history[len(prefix_history)]
            arguments = cause.get("arguments")
            arguments = json.loads(arguments) if isinstance(arguments, str) else arguments
            if (cause.get("type") != "function_call" or cause.get("name") != action["name"]
                    or arguments != action["arguments"] or cause.get("call_id") in calls):
                raise ParentInputProblem("parent_effective_source_tail_conflicts_with_delivered_prefix")
            prepared = [message for message in full_history if message.get("type") == "function_call_output"
                and message.get("call_id") == cause.get("call_id")]
            if len(prepared) != 1 or json.loads(prepared[0]["output"]) != result:
                raise ParentInputProblem("parent_effective_source_tail_prepared_result_mismatch")
            # The action happened and its exact effects remain auditable, but
            # no editor received this prepared output in its native request.
            provenance["prepared_unconsumed"] = True
            result = {"status": "not_delivered"}
    return receipt, result, provenance


def _verify_ordered_source_history(root: _Root, *, prefix: str, operations: list[str],
                                   start_view: str, final_view: str, registry: dict[str, Any] | None,
                                   source_store: CaptureStore) -> dict[str, Any] | None:
    current = start_view
    with source_store.verification_batch():
        for operation in operations:
            receipt = root.read(prefix + operation + ".json")[0]
            if receipt["before_view"] != current or registry is not None and receipt["before_registry"] != digest(registry):
                raise ParentInputProblem("parent_source_view_registry_chain_mismatch")
            before, after = source_store.get_view(current), source_store.get_view(receipt["after_view"])
            if (after.capture_digests[:len(before.capture_digests)] != before.capture_digests
                    or after.legacy_resolvers != before.legacy_resolvers):
                raise ParentInputProblem("parent_source_view_history_regressed")
            current, registry = after.digest, receipt["registry_state"]
    if current != final_view:
        raise ParentInputProblem("parent_source_history_final_view_mismatch")
    return registry


@historical_verification_operation
def load_parent_inputs(parent_root: Path, page_id: str, *, seed_root: Path,
                       lineage_roots: Mapping[str, Path] | None = None,
                       owner_input_bundle: GuideOwnerInputBundle | Path | None = None,
                       _read_context: VerifiedArchiveReadContext | None = None,
                       _accepted_authoring: GuideArtifactBinding | None = None,
                       _seed_root_id: str = "correction-seed") -> LoadedCorrectionInputs:
    # One import is one immutable-object verification operation. This is the
    # existing bounded cache, discarded on return, not a cross-run trust cache.
    with ExitStack() as verification:
        active = active_archive_read_context()
        if _read_context is not None and active is not _read_context:
            verification.enter_context(_read_context.reading(page_id, scratch_root=seed_root.parent))
        require_archive_read_page(page_id)
        require_archive_read_scratch(seed_root)
        return _load_parent_inputs(parent_root, page_id, seed_root=seed_root,
                                   lineage_roots=lineage_roots, verification=verification,
                                   owner_input_bundle=owner_input_bundle, _seed_root_id=_seed_root_id,
                                   **({"_accepted_authoring": _accepted_authoring} if _accepted_authoring is not None else {}))


def _load_finalized_selection(parent: _Root, relative: str, *, reference: GuideArtifactBinding | None,
                              roots: Mapping[str, Path]) -> tuple[GuideSelection, GuideArtifactBinding]:
    """Read the declared host result; the caller still reproduces its selection."""
    if reference is not None:
        verified = verify_artifact_binding(reference, roots)
        value, reference = verified.value, verified.binding
    else:
        value, reference = parent.read(relative + "guide-selection.json", manifested=True)
    return GuideSelection.model_validate(value), reference


def _read_owner_phase(root: _Root, path: str, *, prefix: str, declared: bool) -> dict[str, Any] | None:
    """An exact producer declaration does not depend on its archive directory."""
    if not path.endswith(".json") or not declared and not path.startswith(prefix + "editorial/"):
        if declared:
            raise ParentInputProblem("parent_owner_native_phase_invalid")
        return None
    value, _ = root.read(path, manifested=True)
    if not isinstance(value, dict) or not {"header", "history", "payload"}.issubset(value):
        if declared:
            raise ParentInputProblem("parent_owner_native_phase_invalid")
        return None
    return value


def _rank_context_subject(phase: _Phase, *, producer: GuideArtifactBinding,
                          derivation: Any, page: InstanceGuideV2, reviewed: _Phase,
                          review_packet: Mapping[str, Any], review_raw_sha256: str) -> str:
    """Route one declared rank producer; full rank/source replay still follows."""
    from pipeline.research.guide_selection_corrections import (
        RankSelectionBindings,
        RankSelectionReconciliation,
    )

    reconciliation = RankSelectionReconciliation.model_validate(phase.artifact["payload"])
    bindings = RankSelectionBindings.model_validate(phase.packet["bindings"])
    delivery = RankApprovalDelivery.model_validate(phase.packet["qualified_review_delivery"])
    source_review = GuideSourceReview.model_validate(reviewed.artifact["payload"])
    subject = review_packet.get("subject", {}).get("id")
    if (producer != derivation.producer_phase
            or digest(phase.artifact["payload"]) != derivation.producer_payload_sha256
            or reconciliation.bindings != bindings
            or subject != page.instance_id
            or phase.artifact["header"].get("subject_id") != subject
            or phase.packet.get("subject", {"id": subject}).get("id") != subject
            or reviewed.artifact["header"].get("subject_id") != subject
            or bindings.page_sha256 != digest(page.model_dump(mode="json"))
            or ("public_page" in review_packet and review_packet["public_page"] != page.model_dump(mode="json"))
            or bindings.source_review_sha256 != digest(source_review.model_dump(mode="json"))
            or phase.packet["independent_source_review"] != source_review.model_dump(mode="json")
            or delivery.qualified_delivery_raw_sha256 != review_raw_sha256
            or delivery.source_packet_sha256 != digest(dict(review_packet))
            or bindings.review_delivery_sha256 != digest(delivery.model_dump(mode="json"))):
        raise ParentInputProblem("parent_owner_rank_context_mismatch")
    return cast(str, subject)


def _rank_phase_subject(phase: _Phase, *, proof: OwnerRankDerivation | None,
                        roots: Mapping[str, _Root] | None) -> str:
    """Resolve only this bundle's exact rank derivation and original review."""
    from pipeline.evaluation.importers import _restore_packet
    from pipeline.research.guide_owner_inputs import verify_native_producer
    from pipeline.research.guide_selection_corrections import HostRankSelectionDerivation

    if proof is None or roots is None:
        raise ParentInputProblem("parent_owner_rank_derivation_missing")
    paths = {key: root.path for key, root in roots.items()}

    def read(reference: GuideArtifactBinding) -> Any:
        roots[reference.root_id].read(reference.path, manifested=True)
        return verify_artifact_binding(reference, paths).value

    derivation = HostRankSelectionDerivation.model_validate(read(proof.derivation))
    producer = phase.root.read(phase.path, manifested=True)[1]
    if producer != derivation.producer_phase:
        raise ParentInputProblem("parent_owner_rank_context_mismatch")
    page = InstanceGuideV2.model_validate(read(proof.original_page))
    reviewed = _completed_phase(roots[proof.source_review.root_id], proof.source_review.path)
    # Authenticate the actual original review request, not merely its header
    # or a self-issued qualified-delivery declaration.
    verify_native_producer(reviewed.root, reviewed)
    read(proof.source_review)
    packet = _restore_packet(reviewed.packet, read(proof.metadata_audit))
    return _rank_context_subject(phase, producer=producer, derivation=derivation, page=page,
        reviewed=reviewed, review_packet=packet, review_raw_sha256=proof.source_review.raw_sha256)


def _page_owns_phase(phase: _Phase, page_id: str, *,
                     rank_derivation: OwnerRankDerivation | None = None,
                     roots: Mapping[str, _Root] | None = None) -> bool:
    """A capture-chain ancestor is not necessarily this page's factual reader."""
    subject = phase.packet.get("subject", {}).get("id")
    header = phase.artifact.get("header")
    if header is not None and header.get("schema_version") in {
            "CaptionResult.v1", "PublicSelectionProposal.v1", "PublicSelectionAssessment.v1"}:
        component_subject = (phase.packet.get("page_id") if header["schema_version"] == "CaptionResult.v1"
            else phase.packet.get("envelope", {}).get("page_id"))
        if subject is not None and subject != component_subject:
            raise ParentInputProblem("parent_owner_native_phase_subject_mismatch")
        subject = component_subject
    if header is not None and header.get("schema_version") == "EntryClaimScopeReview.v1":
        # Earlier scope producers bind the page inside their immutable typed
        # input, not a generic subject envelope. New producers include both;
        # neither field may override a contradictory native header or peer.
        scope_subject = phase.packet.get("scope_review_inputs", {}).get("page_id")
        if subject is not None and scope_subject != subject:
            raise ParentInputProblem("parent_owner_native_phase_subject_mismatch")
        subject = scope_subject
    if header is not None and header.get("schema_version") == "RankSelectionReconciliation.v1":
        rank_subject = _rank_phase_subject(phase, proof=rank_derivation, roots=roots)
        if subject is not None and subject != rank_subject:
            raise ParentInputProblem("parent_owner_native_phase_subject_mismatch")
        subject = rank_subject
    if header is not None and header.get("subject_id") != subject:
        raise ParentInputProblem("parent_owner_native_phase_subject_mismatch")
    return isinstance(subject, str) and subject == page_id


def _selection_producer_root(parent: _Root, reference: GuideArtifactBinding | None, *,
                             roots: Mapping[str, _Root], artifact_roots: Mapping[str, Path]) -> _Root:
    """Resolve the exact declared native producer, retaining legacy parent lookup."""
    if reference is None:
        return parent
    verify_artifact_binding(reference, artifact_roots)
    selected = roots[reference.root_id]
    selected.read(reference.path, manifested=True)
    return selected


def _declared_selection_children(bundle: Any, *, parent: _Root, page_id: str,
        roots: Mapping[str, _Root], artifact_roots: Mapping[str, Path]) -> tuple[PageMetadata, ...]:
    """Read missing host navigation inputs from their exact native consumer."""
    from pipeline.research.guide_owner_inputs import (
        selection_producer_children,
        verify_native_producer,
    )

    reference = bundle.producers.selection_proposal
    if reference is None:
        raise ParentInputProblem("parent_child_metadata_missing_declared_selection")
    selected = _selection_producer_root(parent, reference, roots=roots, artifact_roots=artifact_roots)
    envelope = selected.read(reference.path, manifested=True)[0]
    rank_overlay = envelope.get("schema_version") == "host_rank_selection_proposal.v1"
    if not rank_overlay and envelope.get("header", {}).get("schema_version") != "SelectionProposal.v1":
        raise ParentInputProblem("parent_declared_selection_child_metadata_producer_unsupported")
    native_path = envelope["producer_phase"] if rank_overlay else reference.path
    origin_id = bundle.native_origins.get(selected.root_id, selected.root_id)
    phase = _completed_phase(selected, native_path, origin=roots[origin_id] if origin_id != selected.root_id else None)
    verify_native_producer(roots[origin_id], phase)
    if (phase.artifact["header"]["schema_version"] != "SelectionProposal.v1"
            or phase.artifact["header"]["subject_id"] != page_id or "child_guides" not in phase.packet):
        raise ParentInputProblem("parent_declared_selection_child_metadata_scope_mismatch")
    if rank_overlay and (digest(phase.artifact["payload"]) != envelope["producer_payload_sha256"]
            or digest(envelope["payload"]) != envelope["payload_sha256"]):
        raise ParentInputProblem("parent_host_selection_producer_mismatch")
    children = selection_producer_children(phase)
    if (len({child.id for child in children}) != len(children)
            or any(child.kind != "instance" or child.parent_zone_id != page_id for child in children)):
        raise ParentInputProblem("parent_declared_selection_child_metadata_scope_mismatch")
    return children


def _retained_provider_index(providers: list[RetainedProviderArchive], actions: list[RetainedSourceAction],
                             library: CaptureLibrary, *, declared: Sequence[OwnerProviderArchive],
                             roots: Mapping[str, Path], seed_root: Path) -> RetainedProviderIndex:
    """Import exact external receipt files before validating their local index."""
    for archive in declared:
        destination = seed_root / "retained-providers" / ("declared-" + digest(archive.model_dump(mode="json"))[:16])
        verified_files: dict[str, bytes] = {}
        for relative, expected in archive.files.items():
            binding = GuideArtifactBinding(root_id=archive.root_id, path=archive.directory + "/" + relative,
                raw_sha256=expected, canonical_payload_sha256=None)
            verify_artifact_binding(binding, roots)
            raw = archive_read_bytes(roots[archive.root_id] / binding.path)
            if sha256(raw).hexdigest() != expected:
                raise ParentInputProblem("parent_provider_artifact_changed")
            verified_files[relative] = raw
        # A repeated declaration must still authenticate its original bytes.
        # Keep one logical archive only when its COMPLETE selected map matches.
        if any(dict(admitted.file_hashes) == archive.files for admitted in providers):
            continue
        for relative, raw in verified_files.items():
            create_only(destination / relative, raw)
        providers.append(RetainedProviderArchive(destination, archive.files))
    return RetainedProviderIndex(providers, actions, library)


def _basis_source_limits(source_packet: Mapping[str, Any] | None) -> tuple[int, int]:
    """Replay declared host framing, never its source/evidence judgments.

    Native run limits can differ after a retained basis was reassembled. Only
    the recorded selector policy and positive limits are inputs here. Actual
    native delivery and research/boundary references regenerate every record,
    selected/mandatory/omitted ID and count; full owner-state equality follows.
    """
    if source_packet is None or "source_selection" not in source_packet:
        return 40000, 256  # Historical assembly before an explicit recipe.
    recipe = source_packet["source_selection"]
    if not isinstance(recipe, dict) or recipe.get("policy") != "original_passages.v1":
        raise ParentInputProblem("parent_basis_source_recipe_invalid")
    chars, records = recipe.get("source_max_chars"), recipe.get("source_max_records")
    if type(chars) is not int or chars <= 0 or type(records) is not int or records <= 0:
        raise ParentInputProblem("parent_basis_source_recipe_invalid")
    return chars, records


def _load_parent_inputs(parent_root: Path, page_id: str, *, seed_root: Path,
                        lineage_roots: Mapping[str, Path] | None,
                        verification: ExitStack,
                        owner_input_bundle: GuideOwnerInputBundle | Path | None = None,
                        _accepted_authoring: GuideArtifactBinding | None = None,
                        _seed_root_id: str = "correction-seed") -> LoadedCorrectionInputs:
    from pipeline.research.guide_owner_inputs import (
        GuideOwnerInputBundle,
        owner_bundle_from_state,
        parse_owner_input_bundle,
        parse_owner_input_state,
        verify_bundle_bindings,
    )

    bundle = (parse_owner_input_bundle(json.loads(archive_read_bytes(owner_input_bundle)))
        if isinstance(owner_input_bundle, Path) else owner_input_bundle)
    parent = _Root(bundle.parent_manifest.root_id if bundle else "parent", parent_root)
    if bundle is None:
        state_path = parent.manifest.get("guide_owner_input_states", {}).get(page_id,
            f"editorial/{page_id}/guide-owner-inputs.json")
        if state_path in parent.files:
            state = parse_owner_input_state(parent.read(state_path, manifested=True)[0])
            if state.frozen_digest != parent.manifest["frozen_digest"]:
                raise ParentInputProblem("parent_owner_state_frozen_mismatch")
            parent.root_id, parent.refs = state.producer_root_id, {}
            parent.manifest_binding = parent.read("run-manifest.json")[1]
            lineage_roots = {**{key: Path(value) for key, value in state.artifact_roots.items()
                if key != state.producer_root_id}, **dict(lineage_roots or {})}
            bundle = owner_bundle_from_state(state, parent.manifest_binding)
    all_roots = {**dict(lineage_roots or {}), parent.root_id: Path(parent_root)}
    native_roots = ({bundle.producers.basis_root_id, *(row.root_id for row in bundle.source_segments),
        *(row.artifact.root_id for row in bundle.source_prefixes), *bundle.native_origins.values(),
        *(row.root_id for row in bundle.native_phases), bundle.producers.entries.root_id,
        *(row.root_id for row in bundle.producers.maps.values()),
        *(reference.root_id for reference in (bundle.producers.roster_floor, bundle.producers.cast,
            bundle.producers.selection_proposal) if reference is not None)} if bundle else set(all_roots))
    roots = {parent.root_id: parent, **{key: _Root(key, path) for key, path in (lineage_roots or {}).items()
        if key in native_roots and key != parent.root_id}}
    if bundle:
        verify_bundle_bindings(bundle, all_roots)
        if (bundle.page_id != page_id or bundle.parent_manifest != parent.manifest_binding
                or bundle.producers.basis_root_id not in roots):
            raise ParentInputProblem("parent_owner_bundle_context_mismatch")
    seed_root = archive_identity_path(Path(seed_root))
    if any(seed_root.is_relative_to(archive_identity_path(path)) or archive_identity_path(path).is_relative_to(seed_root) for path in all_roots.values()):
        raise ParentInputProblem("correction_seed_overlaps_parent_inputs")
    report, _ = parent.read("guide-report.json")
    if page_id not in report["pages"]:
        raise ParentInputProblem("parent_page_not_in_report")
    saved = bundle is None and report.get("schema_version") == "saved_pilot_diagnostic_report.v3" and "route" not in report
    if bundle is None and not saved and (report.get("schema_version"), report.get("route")) not in {
            ("guide_preview_report.v2", "research-guide-preview"), ("guide_preview_report.v3", "research-guide-preview")}:
        raise ParentInputProblem("parent_report_route_unsupported")
    if report.get("run_id") != parent.manifest["frozen"]["run_id"]:
        raise ParentInputProblem("parent_report_run_mismatch")
    base = extension = origin = extension_origin = None
    if saved:
        lineage, _ = parent.read("checkpoint-lineage.json", manifested=True)
        base = next((root for root in roots.values() if root.manifest_binding.raw_sha256 == lineage["checkpoint_manifest_sha256"]), None)
        extension = next((root for root in roots.values() if root.manifest_binding.raw_sha256 == lineage["research_extension_manifest_sha256"]), None)
        if base is None or extension is None:
            raise ParentInputProblem("parent_explicit_checkpoint_lineage_missing")
        if (base.manifest.get("schema_version") != "saved_pilot22_checkpoint_diagnostic.v2"
                or extension.manifest.get("schema_version") != "saved_pilot27_data_extension.v3"
                or extension.manifest["base_checkpoint_manifest_sha256"] != base.manifest_binding.raw_sha256
                or extension.manifest["base_admitted_view"] != base.manifest["admitted_checkpoint_view"]):
            raise ParentInputProblem("parent_checkpoint_extension_binding_mismatch")
        origin = next((root for root in roots.values() if root.manifest_binding.raw_sha256 == base.manifest["source_run_manifest_sha256"]), None)
        extension_origin = next((root for root in roots.values() if root.manifest.get("frozen_digest") == extension.manifest["origin_frozen_digest"]), None)
        if origin is None or extension_origin is None:
            raise ParentInputProblem("parent_input_missing_delivery_authority")
    source_basis = roots[bundle.producers.basis_root_id] if bundle else base or parent
    basis_prefix = bundle.producers.basis_prefix if bundle else "checkpoint/" if base else ""
    relative = f"editorial/{page_id}/"
    summary, _ = source_basis.read(basis_prefix + relative + "guide-basis-summary.json", manifested=True)
    research_raw, _ = source_basis.read(basis_prefix + relative + "guide-reconciled-research.json", manifested=True, member="payload")
    research = GuideResearchPayload.model_validate(research_raw)
    boundary = GuideBoundaryCheckPayload.model_validate(summary["boundary"])
    if research.brief.model_dump(mode="json") != summary["brief"]:
        raise ParentInputProblem("parent_reconciled_brief_mismatch")
    basis_origin = roots.get(bundle.native_origins.get(source_basis.root_id, "")) if bundle else origin
    basis_phases = [_completed_phase(source_basis, basis_prefix + path, origin=basis_origin) for path in summary["phase_paths"]]
    if bundle:
        from pipeline.research.guide_owner_inputs import verify_native_producer

        for phase in basis_phases:
            verify_native_producer(basis_origin or source_basis, phase)
    reconciled = next(phase for phase in basis_phases if phase.path.endswith("guide-reconciled-research.json"))
    _validate_reconciliation(research, GuideResearchPayload.model_validate(reconciled.packet["provisional_research"]),
        GuideBoundaryCheckPayload.model_validate(reconciled.packet["independent_boundary"]), offered_evidence_ids=reconciled.delivered)
    depiction = reconciled.packet.get("depiction_key")
    representation_refs = reconciled.packet.get("representation_refs")
    if not isinstance(depiction, str) or not depiction or not isinstance(representation_refs, list) or not representation_refs:
        raise ParentInputProblem("parent_depiction_or_representation_binding_missing")
    entries_root = roots[bundle.producers.entries.root_id] if bundle else parent if relative + "guide-entries.json" in parent.files else source_basis
    entries_prefix = "" if entries_root is parent else basis_prefix
    entries_path = bundle.producers.entries.path if bundle else entries_prefix + relative + "guide-entries.json"
    entries_raw, entries_ref = entries_root.read(entries_path, manifested=True)
    entries = TypeAdapter(GuideEntries).validate_json(canonical_bytes(entries_raw))
    row = report["pages"][page_id]
    from pipeline.research.guide_authoring_artifacts import (
        GuideAuthoringArtifactsV1,
        GuideAuthoringArtifactsV2,
        GuideReviewArtifactsV1,
        HostCompositionProducerV1,
        HostCompositionProducerWeb,
        NativeWholeDraftProducerV1,
        SavedGuideOutputV1,
        read_model,
        validate_authoring_artifacts,
    )

    if _accepted_authoring is not None:
        # Only the explicit component intake supplies this qualified selection.
        # The old report/state/review remain unchanged in their own namespace.
        if (bundle is None or Path(all_roots[_accepted_authoring.root_id]).resolve() != parent.path.resolve()
                or parent.manifest["artifacts"].get(_accepted_authoring.path) != _accepted_authoring.raw_sha256):
            raise ParentInputProblem("accepted_authoring_not_manifested_in_parent")
        selected = read_model(_accepted_authoring, all_roots, GuideAuthoringArtifactsV2)
        output = read_model(selected.saved_output, all_roots, SavedGuideOutputV1)
        row = {**output.row(), "selected_output": {"authoring": _accepted_authoring.model_dump(mode="json")}}
    explicit_authoring_ref = row.get("selected_output", {}).get("authoring")
    authoring_ref = (GuideArtifactBinding.model_validate(explicit_authoring_ref) if explicit_authoring_ref else
                     getattr(bundle, "authoring_output", None))
    authoring = read_model(authoring_ref, all_roots, GuideAuthoringArtifactsV1) if authoring_ref else None
    saved_output = read_model(authoring.saved_output, all_roots, SavedGuideOutputV1) if authoring else None
    if authoring is not None:
        assert saved_output is not None
        validate_authoring_artifacts(authoring, all_roots, native_origins=bundle.native_origins if bundle else {})
        if (authoring.page_id != page_id or authoring.depiction_key != depiction
                or saved_output.row() != {key: row.get(key) for key in ("page", "prepared_draft", "page_sha256", "views")}):
            raise ParentInputProblem("parent_explicit_authoring_output_mismatch")
    raw_review = parent.read(row["review"], manifested=True)[0] if row.get("review") else None
    explicit_review = (read_model(bundle.reviewed_output, all_roots, GuideReviewArtifactsV1)
        if bundle and getattr(bundle, "reviewed_output", None) is not None else None)
    selected_review_root = parent
    selected_review_reference = None
    if explicit_review is not None and raw_review is not None:
        if (explicit_review.authoring != authoring_ref or authoring is None
                or explicit_review.saved_output != authoring.saved_output
                or verify_artifact_binding(explicit_review.review_result, all_roots).value != raw_review
                or explicit_review.source_review.path != raw_review["phase_paths"][0]):
            raise ParentInputProblem("parent_explicit_review_output_mismatch")
        selected_review_reference = explicit_review.source_review
        root_id = selected_review_reference.root_id
        if root_id not in all_roots:
            raise ParentInputProblem("parent_explicit_review_root_unselected")
        if root_id not in roots:
            roots[root_id] = _Root(root_id, all_roots[root_id])
        selected_review_root = roots[root_id]
        selected_phase = verify_artifact_binding(selected_review_reference, all_roots).value
    else:
        selected_phase = parent.read(raw_review["phase_paths"][0], manifested=True)[0] if raw_review else None
    if bundle and raw_review:
        origin_id = bundle.native_origins.get(selected_review_root.root_id, selected_review_root.root_id)
        if origin_id not in roots:
            roots[origin_id] = _Root(origin_id, all_roots[origin_id])
        origin = roots[origin_id]
        reviewed_phase = _completed_phase(selected_review_root, raw_review["phase_paths"][0],
            origin=origin if origin is not selected_review_root else None)
        verify_native_producer(origin, reviewed_phase)
    source_view_phase = selected_phase
    if source_view_phase is None and not saved and entries.phase_paths and not bundle:
        source_view_phase = parent.read(entries.phase_paths[-1], manifested=True)[0]
    if bundle:
        store_root = all_roots[bundle.source_store_root_id] if bundle.source_store_root_id else parent.path
        view = _ConfinedCaptureStore(store_root / "sources/objects").get_view(bundle.source_segments[-1].final_view)
    elif source_view_phase is not None:
        resolution = resolve_phase_documents(parent, source_view_phase)
        view = resolution.source_view
    elif saved:
        assert extension is not None
        snapshot, _ = parent.read("checkpoint-source-view.json", manifested=True)
        view_value, _ = parent.read(f"sources/objects/views/{snapshot['source_view_ref'][:2]}/{snapshot['source_view_ref']}.json")
        view = SourceView.model_validate_json(canonical_bytes(view_value))
        if view.digest != extension.manifest["admitted_checkpoint_view"]:
            raise ParentInputProblem("parent_checkpoint_reader_view_mismatch")
    else:
        raise ParentInputProblem("parent_selected_source_phase_missing")
    initial = (verify_artifact_binding(bundle.initial_source_view, all_roots).value if bundle else
        parent.read("checkpoint-source-view.json" if saved else "source-view.json", manifested=True)[0])
    bindings = {key: CaptureBinding.model_validate(value) for key, value in initial["bindings"].items()}
    source_store_root = all_roots[bundle.source_store_root_id] if bundle and bundle.source_store_root_id else parent.path
    source_store = _ConfinedCaptureStore(source_store_root / "sources/objects")
    if not source_store.root.resolve().is_relative_to(archive_physical_path(source_store_root)):
        raise ParentInputProblem("parent_capture_store_path_escape")
    destination = CaptureStore(seed_root / "objects")
    verification.enter_context(source_store.verification_batch())
    verification.enter_context(destination.verification_batch())
    _copy_view(source_store, destination, view)
    library = CaptureLibrary(destination, view, bindings=bindings)
    setattr(library, "_retained_reader_views", {})
    setattr(library, "_retained_readers", {})
    full_bindings = library.manifest()["bindings"]
    view_ids = {view.digest, initial["source_view_ref"]}
    if bundle:
        for segment in bundle.source_segments:
            for operation in segment.operations:
                receipt = roots[segment.root_id].read(segment.journal_prefix + operation + ".json")[0]
                view_ids.update((receipt["before_view"], receipt["after_view"]))
    for selected_root in roots.values():
        if selected_root is not parent and selected_root not in (base, extension):
            continue
        journal_paths = [path for path in selected_root.files if path.startswith(("checkpoint/source-results/", "source-results/"))]
        if selected_root is parent:
            journal_paths = []
            for path in parent.files:
                if path.startswith("editorial/") and path.endswith(".json"):
                    value = parent.read(path, manifested=True)[0]
                    if isinstance(value, dict) and "header" in value and "payload" in value:
                        journal_paths.extend("sources/results/" + item["operation_id"] + ".json" for item in value.get("source_reads", []))
        for path in journal_paths:
            receipt = selected_root.read(path)[0]
            view_ids.update((receipt["before_view"], receipt["after_view"]))
    with source_store.verification_batch(), destination.verification_batch():
        for key in view_ids:
            retained = source_store.get_view(key)
            if set(retained.capture_digests).issubset(view.capture_digests):
                destination.put_view(retained)
                reader_digest = reader_view_digest(key, {capture: full_bindings[capture] for capture in retained.capture_digests})
                getattr(library, "_retained_reader_views")[reader_digest] = retained
    phases: list[_Phase] = []
    groups = ([(roots[reference.root_id], "", roots.get(bundle.native_origins.get(reference.root_id, "")), [reference.path])
        for reference in bundle.native_phases] if bundle and bundle.native_phases else
        [(source_basis, basis_prefix, basis_origin, list(source_basis.files)), (parent, "", None, list(parent.files))])
    for selected_root, prefix, selected_origin, selected_paths in groups:
        for path in selected_paths:
            value = _read_owner_phase(selected_root, path, prefix=prefix,
                declared=bool(bundle and bundle.native_phases))
            if value is None:
                continue
            # Later capture views are not members of this selected phase.
            phase_actions = value.get("source_reads", [])
            if phase_actions:
                journal_prefix = (next(segment.journal_prefix for segment in bundle.source_segments
                    if segment.root_id == selected_root.root_id) if bundle else
                    "checkpoint/source-results/" if selected_root is base else "sources/results/")
                last, _ = selected_root.read(journal_prefix + phase_actions[-1]["operation_id"] + ".json")
                after = source_store.get_view(last["after_view"])
                if not set(after.capture_digests).issubset(view.capture_digests):
                    continue
            phase = _completed_phase(selected_root, path, origin=selected_origin)
            if bundle:
                from pipeline.research.guide_owner_inputs import verify_native_producer

                verify_native_producer(selected_origin or selected_root, phase)
            if not any(old.root is phase.root and old.path == phase.path for old in phases):
                phases.append(phase)
        if source_basis is parent and not (bundle and bundle.native_phases):
            break
    if bundle:
        from pipeline.evaluation.importers import _request_delivery

        for source_prefix in bundle.source_prefixes:
            selected_root = roots[source_prefix.artifact.root_id]
            value = verify_artifact_binding(source_prefix.artifact, all_roots).value
            packet = value["phase_packet"]
            if packet.get("subject", {}).get("id") != page_id:
                raise ParentInputProblem("parent_owner_source_prefix_subject_mismatch")
            if (value.get("frozen_digest") != selected_root.manifest["frozen_digest"]
                    or value.get("input_digest") != digest({"packet": packet, "prior_history": None,
                                                           "authorized_registry_corrections": None})
                    or value["last_terminal"]["operation_id"] != source_prefix.operation_id):
                raise ParentInputProblem("parent_source_prefix_binding_mismatch")
            status, history = _request_delivery(cast(Any, selected_root),
                {"header": {"model_operation_id": source_prefix.operation_id}, "history": value["history"]})
            if status != "verified_request_prefix":
                raise ParentInputProblem("parent_source_prefix_native_delivery_unverified")
            # This is source-only proof from the real failed request. Its raw
            # artifact remains failed; it is never supplied as a model decision.
            actual_ids = _offered(packet)[0]
            for message in history:
                if message.get("type") == "function_call_output":
                    actual_ids |= _offered(json.loads(message["output"]))[0]
            phases.append(_Phase(selected_root, source_prefix.artifact.path, value, packet,
                frozenset(actual_ids), tuple(history)))
    actions: list[RetainedSourceAction] = []
    receipts: dict[str, dict[str, Any]] = {}
    delivered_refs = []
    for phase in phases:
        owned = _page_owns_phase(phase, page_id,
            rank_derivation=bundle.rank_derivation if bundle else None, roots=roots)
        if owned and any(row.get("document_id") not in library.documents for row in _rows(phase.packet)):
            continue
        if owned:
            _restore_records(library, _rows(phase.packet))
        offered = _offered(phase.packet)[0]
        for action in phase.artifact.get("source_reads", []):
            journal_prefix = (next(segment.journal_prefix for segment in bundle.source_segments
                if segment.root_id == phase.root.root_id) if bundle else
                "checkpoint/source-results/" if phase.root is base else "sources/results/")
            native_origin = roots.get(bundle.native_origins.get(phase.root.root_id, "")) if bundle else origin if phase.root is base else None
            receipt, result, provenance = _journal(phase.root, phase, action, origin=native_origin,
                prefix=journal_prefix)
            receipts[action["operation_id"]] = receipt
            # Foreign-page acquisitions may be necessary to prove the physical
            # capture/registry chain. They grant no original or offer authority
            # to this page, even when both pages use the same document.
            if not owned:
                continue
            _restore_records(library, list(receipt["issued_records"].values()))
            _restore_records(library, _rows(result))
            actions.append(RetainedSourceAction(action["operation_id"], action["name"], action["arguments"], result,
                frozenset(offered), provenance))
            if "delivery" in provenance:
                delivered_refs.append(provenance["delivery"])
            offered |= _offered(result)[0]
    if extension is not None:
        assert extension_origin is not None
        for original, path in extension.manifest["admissions"].items():
            admitted, _ = extension.read(path, manifested=True)
            phase = _completed_phase(extension_origin, original)
            phases.append(phase)
            if (extension_origin.files.get(original) != admitted["artifact_sha256"]
                    or admitted["payload"] != phase.artifact["payload"] or admitted["initial_packet"] != phase.packet):
                raise ParentInputProblem("parent_extension_admission_mismatch")
            owned = _page_owns_phase(phase, page_id,
            rank_derivation=bundle.rank_derivation if bundle else None, roots=roots)
            if owned:
                _restore_records(library, _rows(phase.packet))
            offered = _offered(phase.packet)[0]
            for action in admitted["source_actions"]:
                receipt, result, provenance = _journal(extension, phase, action, prefix="source-results/", delivery_prefix="deliveries/")
                receipts[action["operation_id"]] = receipt
                if not owned:
                    continue
                _restore_records(library, list(receipt["issued_records"].values()))
                _restore_records(library, _rows(result))
                actions.append(RetainedSourceAction(action["operation_id"], action["name"], action["arguments"], result,
                    frozenset(offered), provenance))
                offered |= _offered(result)[0]
                if "delivery" in provenance:
                    delivered_refs.append(provenance["delivery"])
    registry_state: dict[str, Any] | None
    if bundle:
        admitted = {(phase.root.root_id, action["operation_id"]) for phase in phases
            for action in phase.artifact.get("source_reads", [])}
        declared = {(segment.root_id, operation) for segment in bundle.source_segments for operation in segment.operations}
        if admitted != declared:
            raise ParentInputProblem("parent_owner_source_chain_scope_mismatch")
        current_view, registry_state = initial["source_view_ref"], EntityRegistry().export_state()
        for segment in bundle.source_segments:
            if segment.start_view != current_view:
                raise ParentInputProblem("parent_owner_source_chain_discontinuous")
            registry_state = _verify_ordered_source_history(roots[segment.root_id], prefix=segment.journal_prefix,
                operations=segment.operations, start_view=current_view, final_view=segment.final_view,
                registry=registry_state, source_store=source_store)
            current_view = segment.final_view
        if current_view != view.digest:
            raise ParentInputProblem("parent_owner_source_chain_final_view_mismatch")
    elif base is not None and extension is not None:
        registry_state = _verify_ordered_source_history(base, prefix="checkpoint/source-results/",
            operations=base.manifest["source_operations"], start_view=base.manifest["base_view"],
            final_view=base.manifest["admitted_checkpoint_view"], registry=None, source_store=source_store)
        registry_state = _verify_ordered_source_history(extension, prefix="source-results/",
            operations=extension.manifest["source_operations"], start_view=extension.manifest["base_admitted_view"],
            final_view=extension.manifest["admitted_checkpoint_view"], registry=registry_state, source_store=source_store)
    else:
        current_view, registry_state = initial["source_view_ref"], EntityRegistry().export_state()
        while current_view != view.digest:
            candidates = [value for value in receipts.values() if value["before_view"] == current_view
                and value["before_registry"] == digest(registry_state) and value["after_view"] != current_view]
            if len({value["after_view"] for value in candidates}) != 1:
                raise ParentInputProblem("parent_source_history_chain_incomplete_or_conflicting")
            chosen = candidates[0]
            current_view, registry_state = chosen["after_view"], chosen["registry_state"]
    assert registry_state is not None
    providers = []
    for provider_root in (parent, base, extension):
        if provider_root is None:
            continue
        provider_prefix = "checkpoint/provider/" if provider_root is base else "provider/" if provider_root is extension else "sources/coordinates/"
        if not archive_is_file(provider_root.path / provider_prefix / "policy.json"):
            continue
        files = [path for path in provider_root.files if path.startswith(provider_prefix)]
        if provider_root is parent:
            # Provider operations are selected by exact admitted source actions,
            # not by files existing somewhere in the archive.
            operations = {action.operation_id for action in actions}
            files = [provider_prefix + "policy.json"]
            for path in archive_glob(provider_root.path / provider_prefix / "operations", "*.json"):
                if not any(path.stem == operation or path.stem.startswith(operation + "-") for operation in operations):
                    continue
                receipt = json.loads(archive_read_bytes(path))
                files.append(path.relative_to(provider_root.path).as_posix())
                files.extend(provider_prefix + "raw/" + key + ".bin" for key in {
                    receipt.get("raw_sha256"), *(r.get("raw_sha256") for r in receipt.get("requests", []))} - {None})
        provider_output = seed_root / "retained-providers" / provider_root.root_id
        hashes = {}
        for path in set(files):
            raw, raw_hash = provider_root.bytes(path)
            relative_provider = path.removeprefix(provider_prefix)
            create_only(provider_output / relative_provider, raw)
            hashes[relative_provider] = raw_hash
        providers.append(RetainedProviderArchive(provider_output, hashes))
    provider_index = _retained_provider_index(providers, actions, library,
        declared=bundle.provider_archives if bundle else (), roots=all_roots, seed_root=seed_root)
    offered_basis = set().union(*(phase.delivered for phase in basis_phases))
    blockers = _basis_blockers(research, boundary, reconciled=True, offered_evidence_ids=offered_basis)
    inventory = finalize_inventory(research, library=library, subject_page_id=page_id,
        depiction_key=depiction,
        offered_evidence_ids=offered_basis, offered_documents={library.record(eid)["document_id"] for eid in offered_basis},
        applicable_representation_refs=representation_refs)
    if inventory.model_dump(mode="json") != summary["inventory"]:
        raise ParentInputProblem("parent_candidate_inventory_does_not_reproduce")
    basis_max_chars, basis_max_records = _basis_source_limits(bundle.basis.source_packet if bundle else None)
    basis = GuideBasis(guide_page_metadata(library, page_id), research.brief, boundary, inventory, research,
        frozenset(offered_basis), frozenset(library.record(eid)["document_id"] for eid in offered_basis),
        select_guide_sources(library, offered_evidence_ids=offered_basis,
            required_evidence_ids=referenced_evidence(research, boundary),
            max_chars=basis_max_chars, max_records=basis_max_records),
        tuple(summary["phase_paths"]), tuple(blockers), True)
    children_path = basis_prefix + relative + "guide-child-metadata.json"
    children_root = source_basis
    if bundle and children_path not in source_basis.files:
        entry_lineage = entries_root.manifest.get("frozen", {}).get("guide_entry_prefix_lineage", {})
        if ((entry_lineage.get("schema_version"), entry_lineage.get("next_owner")) in {
                ("guide_entry_prefix_lineage.v3", "story_followup"),
                ("guide_entry_prefix_lineage.v4", "story_initial")}
                and entry_lineage.get("page_id") == page_id):
            # The accepted story parent stopped before child metadata existed.
            # Its fresh entries producer owns the now-qualified navigation.
            children_root = entries_root
            children_path = relative + "guide-child-metadata.json"
    children: tuple[PageMetadata, ...]
    if bundle and basis.metadata.kind == "instance" and children_path not in children_root.files:
        children = ()  # Instance guides have no child-instance landmark catalog.
    elif (bundle and children_path not in children_root.files
            and not archive_is_file(children_root.path / children_path)):
        children = _declared_selection_children(bundle, parent=parent, page_id=page_id,
            roots=roots, artifact_roots=all_roots)
    else:
        children_raw, _ = children_root.read(children_path, manifested=True)
        children = tuple(PageMetadata(**value) for value in children_raw["child_guides"])
    if not (bundle and basis.metadata.kind == "instance" and not children):
        child_resolution = resolve_child_metadata(children, entries=entries, library=library)
        if tuple(child_resolution.child_guides) != children:
            raise ParentInputProblem("parent_child_metadata_does_not_reproduce")
        if not bundle:
            entries = child_resolution.entries
    cast_proposal = None
    if entries.cast is not None:
        floor_path = basis_prefix + relative + "guide-roster-floor.json"
        floor_root = source_basis
        if bundle and bundle.producers.roster_floor is not None:
            floor_path = bundle.producers.roster_floor.path
            floor_root = roots[bundle.producers.roster_floor.root_id]
        floor_phase = next((phase for phase in phases if phase.root is floor_root and phase.path == floor_path), None)
        if floor_phase is None:
            raise ParentInputProblem("parent_independent_roster_floor_missing")
        floor = RosterFloorPayload.model_validate(floor_phase.artifact["payload"])
        floor_rows, _ = finalize_roster_floor(floor, library=library, offered_evidence_ids=floor_phase.delivered,
            roster_evidence_ids=floor_phase.packet["roster_unit_evidence_ids"])
        cast_path = relative + "diagnostic-cast-input.json" if saved else relative + "guide-cast-research.json"
        cast_root = parent
        if bundle and bundle.producers.cast is not None:
            cast_root, cast_path = roots[bundle.producers.cast.root_id], bundle.producers.cast.path
        elif cast_path not in parent.files:
            cast_root, cast_path = source_basis, basis_prefix + relative + "guide-cast-research.json"
        cast_value, _ = cast_root.read(cast_path, manifested=True)
        if bundle and "header" in cast_value:
            cast_phase = _completed_phase(cast_root, cast_path,
                origin=roots.get(bundle.native_origins.get(cast_root.root_id, "")))
            verify_native_producer(roots.get(bundle.native_origins.get(cast_root.root_id, ""), cast_root), cast_phase)
        cast_proposal = CastResearchPayload.model_validate(cast_value["payload"])
        if saved and "original_payload_sha256" in cast_value:
            prior = source_basis.read(basis_prefix + relative + "guide-cast-research.json", manifested=True, member="payload")[0]
            if digest(prior) != cast_value["original_payload_sha256"]:
                raise ParentInputProblem("parent_corrected_cast_origin_mismatch")
        rank_floor = {item["key"]: RankOnlyCoverageProposal.model_validate(item["rank_only_coverage"])
                      for item in floor_rows if item.get("rank_only_coverage") is not None}
        observed = {item["key"] for item in floor_rows}
        required = {item["key"] for item in floor_rows if item["classification"] in {"boss", "mini_boss", "duplicate_form"}} | rank_floor.keys()
        cast_offered = set(entries.offered_evidence_ids) | set().union(*(action.offered_evidence_ids | _offered(action.result)[0] for action in actions))
        restored_cast = finalize_cast_research(cast_proposal, brief=basis.brief, library=library, instance_id=page_id,
            depiction_key=depiction, offered_evidence_ids=cast_offered,
            offered_documents={library.record(eid)["document_id"] for eid in cast_offered},
            applicable_representation_refs=representation_refs, observed_roster_keys=observed, required_roster_keys=required,
            require_explicit_presence=not saved, rank_only_floor=rank_floor, source_questions=entries.source_questions)
        if entries.source_packet.get("cast_role_return") is not None:
            from pipeline.research.guide_cast_role_return import CastRoleReturnReceipt
            from pipeline.research.guide_correction_contracts import CastRoleReturnScope

            role_receipt = CastRoleReturnReceipt.model_validate(entries.source_packet["cast_role_return"])
            role_request = parse_correction_request_json(canonical_bytes(
                verify_artifact_binding(role_receipt.authority, all_roots).value))
            if not isinstance(role_request.work_scope, CastRoleReturnScope):
                raise ParentInputProblem("parent_cast_role_request_changed")
            predecessor = TypeAdapter(GuideEntries).validate_json(canonical_bytes(
                verify_artifact_binding(role_request.work_scope.entries, all_roots).value))
            # Original cast proof belongs to the unchanged predecessor. The
            # exact successor is authenticated below by its native role pair.
            restored_prior = predecessor.cast
            if predecessor.source_packet.get("roster_question_relevance") is not None:
                ref = GuideArtifactBinding.model_validate(predecessor.source_packet["roster_question_relevance"]["predecessor_entries"])
                restored_prior = TypeAdapter(GuideEntries).validate_json(canonical_bytes(verify_artifact_binding(ref, all_roots).value)).cast
            if restored_cast != restored_prior:
                raise ParentInputProblem("parent_cast_role_original_cast_does_not_reproduce")
        elif entries.source_packet.get("roster_question_relevance") is not None:
            from pipeline.research.guide_question_dependencies import (
                qualify_roster_question_relevance,
            )

            proof = entries.source_packet["roster_question_relevance"]
            predecessor = GuideArtifactBinding.model_validate(proof["predecessor_entries"])
            prior_entries = TypeAdapter(GuideEntries).validate_json(canonical_bytes(
                verify_artifact_binding(predecessor, all_roots).value))
            if restored_cast != prior_entries.cast:
                raise ParentInputProblem("parent_roster_relevance_cast_predecessor_does_not_reproduce")
            qualify_roster_question_relevance(entries, roots=all_roots,
                native_origins=bundle.native_origins if bundle else {})
        elif entries.source_packet.get("cast_public_link_intent") is not None:
            from pipeline.research.guide_cast import qualify_cast_public_link_intent

            proof = entries.source_packet["cast_public_link_intent"]
            predecessor = GuideArtifactBinding.model_validate(proof["predecessor_entries"])
            prior_entries = TypeAdapter(GuideEntries).validate_json(canonical_bytes(
                verify_artifact_binding(predecessor, all_roots).value))
            if restored_cast != prior_entries.cast:
                raise ParentInputProblem("parent_public_link_intent_cast_predecessor_does_not_reproduce")
            qualify_cast_public_link_intent(entries, roots=all_roots, library=library,
                native_origins=bundle.native_origins if bundle else {})
        elif restored_cast != entries.cast:
            raise ParentInputProblem("parent_cast_does_not_reproduce")
    # Failed focused owner packets are not full partitions. Preserve all old
    # observations and incorporate their explicitly bound added observations.
    story_question_augmentation = None
    failure_path = relative + "diagnostic-principal-entries-failed.json"
    if failure_path in parent.files:
        failure, failure_reference = parent.read(failure_path, manifested=True)
        packet = failure["phase_packet"]
        if (failure["frozen_digest"] != parent.manifest["frozen_digest"]
                or failure["input_digest"] != digest({"packet": packet, "prior_history": None, "authorized_registry_corrections": None})):
            raise ParentInputProblem("parent_failed_owner_packet_binding_mismatch")
        from pipeline.evaluation.importers import _request_delivery

        status, _ = _request_delivery(cast(Any, parent), {"header": {"model_operation_id": failure["last_terminal"]["operation_id"]},
                                                       "history": failure["history"]})
        if status != "verified_request_prefix":
            raise ParentInputProblem("parent_failed_owner_delivery_unverified")
        _restore_records(library, _rows(packet))
        lookup = {quest.key: quest for quest in entries.quests}
        lookup.update({quest.key: quest for quest in (QuestObservation.model_validate(value) for value in packet["quest_observations"])})
        offered = set(entries.offered_evidence_ids) | _offered(packet)[0]
        questions = tuple(Question.model_validate(value) for value in packet["prior_source_questions"])
        validate_question_continuity(questions, entries.source_questions)
        if referenced_evidence(questions) - offered:
            raise ParentInputProblem("parent_retained_question_evidence_undelivered")
        from pipeline.research.guide_owner_inputs import (
            OwnerStoryQuestionAugmentation,
            derive_story_question_baseline,
        )

        story_successor = None
        if entries.story_decisions is not None:
            producers = [phase for phase in phases
                if phase.artifact.get("payload") == entries.story_decisions.model_dump(mode="json")]
            if len(producers) != 1:
                raise ParentInputProblem("parent_retained_story_question_producer_ambiguous")
            original_producer = producers[0]
            story_question_augmentation = OwnerStoryQuestionAugmentation(
                story_producer=original_producer.root.read(original_producer.path, manifested=True)[1],
                question_packet=failure_reference)
            story_successor = derive_story_question_baseline(entries.story_decisions, questions)
        entries = replace(entries, quests=tuple(lookup.values()), offered_evidence_ids=frozenset(offered),
            offered_documents=frozenset(library.record(eid)["document_id"] for eid in offered), source_packet=packet,
            source_questions=questions, story_decisions=story_successor)
    selection_path = relative + "guide-entry-selection.json"
    selection_root = _selection_producer_root(parent, bundle.producers.selection_proposal if bundle else None,
        roots=roots, artifact_roots=all_roots)
    if bundle and bundle.producers.selection_proposal is not None:
        selection_path = bundle.producers.selection_proposal.path
    if bundle is None and relative + "guide-authoring-basis.json" in parent.files:
        authoring_basis = parent.read(relative + "guide-authoring-basis.json", manifested=True)[0]
        selection_path = authoring_basis["entry_selection_phase"]
    original_selection = selection_root.read(selection_path, manifested=True, member="payload")[0] if selection_path in selection_root.files else None
    if original_selection is not None:
        envelope = selection_root.read(selection_path, manifested=True)[0]
        if envelope.get("schema_version") == "host_rank_selection_proposal.v1":
            producer = selection_root.read(envelope["producer_phase"], manifested=True, member="payload")[0]
            if digest(producer) != envelope["producer_payload_sha256"] or digest(original_selection) != envelope["payload_sha256"]:
                raise ParentInputProblem("parent_host_selection_producer_mismatch")
        if bundle and envelope.get("schema_version") not in {"host_rank_selection_derivation.v1", "host_rank_coverage_return.v1"}:
            native_path = envelope.get("producer_phase", selection_path)
            native_origin = roots.get(bundle.native_origins.get(selection_root.root_id, ""))
            native_selection = _completed_phase(selection_root, native_path, origin=native_origin)
            verify_native_producer(native_origin or selection_root, native_selection)
            from pipeline.research.guide_owner_inputs import selection_producer_children

            if selection_producer_children(native_selection) != children:
                raise ParentInputProblem("parent_selection_child_metadata_mismatch")
            if envelope.get("schema_version") == "host_rank_selection_proposal.v1":
                from pipeline.research.guide_selection_corrections import (
                    pending_selection_rank_obligations,
                )

                assembled = SelectionProposal.model_validate(native_selection.artifact["payload"])
                for coverage in assembled.coverage:
                    if coverage.section == "characters":
                        coverage.provisional_obligations = pending_selection_rank_obligations(entries.cast, assembled.questions)
                if assembled.model_dump(mode="json") != original_selection:
                    raise ParentInputProblem("parent_host_selection_derivation_mismatch")
    proposal = SelectionProposal.model_validate(original_selection) if original_selection is not None else None
    selection, selection_ref = (_load_finalized_selection(parent, relative,
        reference=bundle.producers.selection if bundle else None, roots=all_roots) if proposal else (None, None))
    if proposal is not None and not entries.source_packet.get("cast_role_return") and not (bundle and bundle.rank_derivation) and finalize_selection(
            proposal, basis=basis, entries=entries, library=library, child_guides=children) != selection:
        raise ParentInputProblem("parent_selection_does_not_reproduce")
    def planning_reference(name: str) -> GuideArtifactBinding | None:
        if authoring is not None:
            return authoring.plan_proposal if name == "guide-plan-0.json" else authoring.prepared_plan
        path = relative + name
        if bundle and bundle.rank_dependencies:
            return cast(GuideArtifactBinding, getattr(bundle.rank_dependencies,
                "plan_proposal" if name == "guide-plan-0.json" else "prepared_plan"))
        if path in parent.files:
            return parent.read(path, manifested=True, member="payload" if name == "guide-plan-0.json" else None)[1]
        candidates = {reference.model_dump_json(): reference for reference in bundle.immutable_inputs
            if reference.path == path and reference.json_member is None} if bundle else {}
        if len(candidates) > 1:
            raise ParentInputProblem("parent_planning_input_ambiguous")
        return next(iter(candidates.values()), None)

    planning_refs = {"guide-plan-0.json": planning_reference("guide-plan-0.json"),
                     "prepared-guide-plan.json": planning_reference("prepared-guide-plan.json")}

    def optional(name: str, model: Any, *, payload: bool = False) -> Any:
        from pipeline.research.guide_authoring import (
            decode_plan_proposal,
            decode_prepared_guide_plan,
        )

        def decode(value: Any) -> Any:
            if model is PlanProposal:
                return decode_plan_proposal(value)
            if model is PreparedGuidePlan:
                return decode_prepared_guide_plan(value)
            return model.model_validate(value)

        path = relative + name
        if name in planning_refs and planning_refs[name] is not None:
            value = verify_artifact_binding(cast(GuideArtifactBinding, planning_refs[name]), all_roots).value
            return decode(value["payload"] if payload and isinstance(value, dict) and "header" in value else value)
        if path not in parent.files:
            return None
        value, _ = parent.read(path, manifested=True, member="payload" if payload else None)
        return decode(value)
    plan_proposal = optional("guide-plan-0.json", PlanProposal, payload=True)
    prepared_plan = optional("prepared-guide-plan.json", PreparedGuidePlan)
    draft_path = authoring.draft.path if authoring else relative + "guide-draft-" + str(row.get("page", "").split("revision-")[-1].split("/")[0]) + ".json" if row.get("page") else ""
    draft_reference = authoring.draft if authoring else bundle.rank_dependencies.author_draft if bundle and bundle.rank_dependencies else None
    if draft_reference is not None:
        draft_value = verify_artifact_binding(draft_reference, all_roots).value
        draft_payload = draft_value.get("payload", draft_value)
    else:
        draft_payload = parent.read(draft_path, manifested=True, member="payload")[0] if draft_path else None
    raw_draft = AuthorDraftPayload.model_validate(draft_payload) if draft_payload else None
    revision = draft_path.removeprefix(relative + "guide-draft-").removesuffix(".json") if draft_path else None
    bound = read_model(authoring.bound_prose, all_roots, BoundAuthorProse) if authoring else optional(f"guide-bound-prose-{revision}.json", BoundAuthorProse) if revision else None
    prepared = PreparedDraft.model_validate(parent.read(row["prepared_draft"], manifested=True)[0]) if row.get("prepared_draft") else None
    if prepared is not None:
        raw_page = parent.read(row["page"], manifested=True)[0]
        if (prepared.page.model_dump(mode="json") != raw_page or prepared.page_sha256 != digest(raw_page)
                or prepared.page_sha256 != row["page_sha256"] or selection is None or prepared_plan is None
                or prepared.selection_sha256 != digest(selection.model_dump(mode="json"))
                or prepared.plan_sha256 != prepared_plan.plan_sha256):
            raise ParentInputProblem("parent_selected_manuscript_binding_mismatch")
    if bound is not None and (bound.original_draft_sha256 != digest(draft_payload) or bound.draft != raw_draft):
        raise ParentInputProblem("parent_original_author_draft_mismatch")
    deferred_quality_plan = (getattr(plan_proposal, "schema_version", None) == "guide_plan_proposal.v2"
        and prepared_plan is not None and selection is not None and authoring is None)
    if prepared_plan is not None and plan_proposal is not None and selection is not None and authoring is None and not deferred_quality_plan:
        plan_reference = planning_refs["guide-plan-0.json"]
        plan_phases = [phase for phase in phases if (
            (phase.root.root_id == plan_reference.root_id and phase.path == plan_reference.path) if plan_reference else
            (phase.root is parent and phase.path == relative + "guide-plan-0.json"))]
        if len(plan_phases) != 1:
            raise ParentInputProblem("parent_plan_exact_native_producer_missing")
        plan_phase = plan_phases[0]
        finalized = finalize_guide_plan(plan_proposal, selection=selection, depiction_key=depiction, library=library,
            offered_evidence_ids=entries.offered_evidence_ids | basis.offered_evidence_ids | plan_phase.delivered,
            required_account_keys=plan_phase.packet["required_chapter_account_keys"],
            allowed_account_keys=plan_phase.packet["allowed_chapter_account_keys"], mode=prepared_plan.mode)
        if finalized != prepared_plan and authoring is None:
            raise ParentInputProblem("parent_plan_does_not_reproduce")
    if bound is not None:
        _validate_bound(bound, library=library)
    retained_link_repair = None
    if authoring is not None and authoring.effective_links is not None and isinstance(
            authoring.producer, (NativeWholeDraftProducerV1, HostCompositionProducerV1, HostCompositionProducerWeb)):
        effective = verify_artifact_binding(authoring.effective_links, all_roots).value
        if effective.get("header", {}).get("schema_version") == "LinkRepair.v1":
            retained_link_repair = LinkRepairPayload.model_validate(effective["payload"])
    if bound is not None:
        repair_path = relative + f"guide-links-{revision}-failed.json"
        if repair_path in parent.files:
            failed, _ = parent.read(repair_path, manifested=True)
            from pipeline.evaluation.importers import _request_delivery

            packet = failed["phase_packet"]
            if (failed["frozen_digest"] != parent.manifest["frozen_digest"]
                    or failed["input_digest"] != digest({"packet": packet, "prior_history": None,
                                                        "authorized_registry_corrections": None})):
                raise ParentInputProblem("parent_failed_link_packet_binding_mismatch")
            terminal = failed["last_terminal"]
            status, _ = _request_delivery(cast(Any, parent),
                {"header": {"model_operation_id": terminal["operation_id"]}, "history": failed["history"]})
            matching = [message for message in failed["history"] if message.get("type") == "function_call"
                and message.get("call_id") == terminal["call_id"]]
            if status != "verified_request_prefix" or len(matching) != 1:
                raise ParentInputProblem("parent_failed_link_delivery_unverified")
            arguments = matching[0]["arguments"]
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
            if arguments != terminal["arguments"]:
                raise ParentInputProblem("parent_failed_link_terminal_mismatch")
            retained_link_repair = LinkRepairPayload.model_validate(arguments)
            if (retained_link_repair.bound_prose_sha256 != bound.bound_prose_sha256
                    or packet["bound_prose_sha256"] != bound.bound_prose_sha256):
                raise ParentInputProblem("parent_failed_link_bound_mismatch")
    review_packet = json.loads(selected_phase["history"][0]["content"]) if selected_phase else None
    source_review = GuideSourceReview.model_validate(raw_review["source_review"]) if raw_review else None
    rank_delivery = None
    if review_packet is not None:
        assert raw_review is not None
        # The review's public source-packet hash is in its precompaction domain.
        from pipeline.evaluation.importers import _restore_packet

        audit = (verify_artifact_binding(explicit_review.metadata_audit, all_roots).value
            if explicit_review is not None and explicit_review.metadata_audit is not None else
            selected_review_root.read(review_packet["source_review_metadata_audit"]["artifact_path"], manifested=True)[0])
        review_packet = _restore_packet(review_packet, audit)
        if digest(review_packet) != raw_review["source_packet_sha256"]:
            raise ParentInputProblem("parent_review_source_packet_mismatch")
        if (prepared is None or review_packet["public_page"] != prepared.page.model_dump(mode="json")
                or digest(review_packet["frozen_selection"]) != prepared.selection_sha256
                or review_packet["chapter_plan"]["plan_sha256"] != prepared.plan_sha256
                or raw_review["page_sha256"] != prepared.page_sha256
                or raw_review["selection_sha256"] != prepared.selection_sha256
                or raw_review["plan_sha256"] != prepared.plan_sha256):
            raise ParentInputProblem("parent_review_manuscript_bindings_mismatch")
        if bundle:
            from pipeline.research.guide_delivery import history_original_records

            assert selected_phase is not None
            review_ids = set(history_original_records(selected_phase["history"]))
        else:
            review_ids = _offered(review_packet)[0]
        rank_delivery = RankApprovalDelivery(qualified_delivery_raw_sha256=(selected_review_reference.raw_sha256
            if selected_review_reference is not None else parent.refs[raw_review["phase_paths"][0]].raw_sha256),
            source_packet_sha256=digest(review_packet), source_snapshot_sha256=_source_snapshot(library, review_ids),
            delivered_evidence_ids=sorted(review_ids), delivered_document_ids=sorted({library.record(eid)["document_id"] for eid in review_ids}))
    map_proposals: dict[str, EntryMapProposal] = {}
    map_producer_refs: dict[str, GuideArtifactBinding] = {}
    for phase in phases:
        if phase.path.endswith("guide-entry-maps.json") and f"/{page_id}/" in phase.path:
            for item in EntryMapPayload.model_validate(phase.artifact["payload"]).entries:
                if item.route_key in map_proposals and map_proposals[item.route_key] != item:
                    raise ParentInputProblem("parent_map_proposal_conflict")
                map_proposals[item.route_key] = item
                map_producer_refs[item.route_key] = phase.root.read(phase.path, manifested=True)[1]
    if bundle and bundle.producers.maps:
        map_proposals = {}
        for route, reference in bundle.producers.maps.items():
            value = verify_artifact_binding(reference, all_roots).value
            raw_payload = value.get("payload", value)
            phase = _completed_phase(roots[reference.root_id], reference.path,
                origin=roots.get(bundle.native_origins.get(reference.root_id, "")))
            verify_native_producer(roots.get(bundle.native_origins.get(reference.root_id, ""), roots[reference.root_id]), phase)
            matching = [item for item in EntryMapPayload.model_validate(raw_payload).entries if item.route_key == route]
            if len(matching) != 1:
                raise ParentInputProblem("parent_owner_map_producer_mismatch")
            map_proposals[route] = matching[0]
    requests = tuple(RequestedCapturePage(entity_id=cast(str, binding.project_page_id), entity_type=cast(Literal["zone", "instance"], binding.entity_type),
        parent_zone_id=binding.parent_zone_id, primary_capture_digest=key) for key, binding in bindings.items()
        if binding.source_role == "primary")
    seed = CaptureResearchInput(schema_version="capture_research_input.v1", store_path="objects", source_view_ref=view.digest,
        bindings=bindings, requested_pages=requests)
    create_only(seed_root / "capture-input.json", canonical_bytes(seed.model_dump(mode="json")))
    native_deliveries = [{"phase_root": phase.root.root_id, "phase_path": phase.path,
        "operation_id": (phase.artifact["header"]["model_operation_id"] if "header" in phase.artifact else
                         phase.artifact["last_terminal"]["operation_id"]),
        **({"source_prefix_only": True} if "header" not in phase.artifact else {}),
        "offered_evidence_ids": sorted(phase.delivered)} for phase in phases]
    source_binding = GuideCorrectionSourceBindings(reader_view_sha256=library.view_digest, capture_view_sha256=view.digest,
        registry_sha256=digest(registry_state), delivery_scope_sha256=digest({"tools": delivered_refs, "native": native_deliveries}))
    record_data = [row for _, row in sorted(library._records.items())]
    record_data = [{**row, **({"pointer": row["pointer"].model_dump(mode="json")} if row.get("pointer") else {})} for row in record_data]
    create_only(seed_root / "retained-records.json", canonical_bytes(record_data))
    create_only(seed_root / "registry.json", canonical_bytes(registry_state))
    all_refs = tuple(sorted((ref for root in roots.values() for ref in root.refs.values()),
                           key=lambda ref: (ref.root_id, ref.path, ref.json_member or "")))
    index = {"schema_version": "guide_correction_import.v1", "page_id": page_id,
        "parent_manifest": parent.manifest_binding.model_dump(mode="json"),
        "artifacts": [ref.model_dump(mode="json") for ref in all_refs],
        "sources": source_binding.model_dump(mode="json"), "record_sha256": digest(record_data),
        "registry_sha256": digest(registry_state)}
    if bundle:
        create_only(seed_root / "owner-input-bundle.json", canonical_bytes(bundle.model_dump(mode="json")))
        index["owner_input_bundle_sha256"] = digest(bundle.model_dump(mode="json"))
    seed_owner = _Root.__new__(_Root)
    seed_owner.root_id, seed_owner.path, seed_owner.refs = _seed_root_id, seed_root, {}
    seed_ref = seed_owner.read("retained-records.json")[1]
    entries_data = TypeAdapter(GuideEntries).dump_python(entries, mode="json")
    entries_data["offered_evidence_ids"] = sorted(entries_data["offered_evidence_ids"])
    entries_data["offered_documents"] = sorted(entries_data["offered_documents"])
    role_data = {
        "entries": entries_data,
        "source_reader": library.manifest(), "capture_view": view.model_dump(mode="json"), "registry": registry_state,
        "source_actions": [{"operation_id": action.operation_id, "name": action.name,
                            "provenance": action.provenance} for action in actions],
        "source_deliveries": {"tool_deliveries": delivered_refs, "native_deliveries": native_deliveries},
        "candidate_inventory": (entries.candidate_inventory or basis.inventory).model_dump(mode="json"),
        "questions": [question.model_dump(mode="json") for question in (proposal.questions if proposal else entries.source_questions)],
        "child_metadata": [TypeAdapter(PageMetadata).dump_python(child, mode="json") for child in children],
        "quest_universe": [quest.model_dump(mode="json") for quest in entries.quests],
        "story_decisions": entries.story_decisions.model_dump(mode="json") if entries.story_decisions else None,
        "maps": {key: value.model_dump(mode="json") for key, value in entries.map_resolutions.items()},
        "provider_proof": [{"directory": archive.directory.relative_to(seed_root).as_posix(),
                            "files": dict(archive.file_hashes)} for archive in providers],
        "offers": [variant.model_dump(mode="json") for variant in provider_index.quest_offer_variants(entries.offered_evidence_ids, library)],
        "cast": entries.cast.model_dump(mode="json") if entries.cast else None,
        "cast_proposal": cast_proposal.model_dump(mode="json") if cast_proposal else None,
        "pending_rank": [item.model_dump(mode="json") for item in entries.cast.pending_rank_coverage] if entries.cast else [],
        "rank_decision": [item.model_dump(mode="json") for item in source_review.rank_coverage_decisions] if source_review else [],
        "retained_link_repair": retained_link_repair.model_dump(mode="json") if retained_link_repair else None,
    }
    create_only(seed_root / "semantic-input-roles.json", canonical_bytes(role_data))
    index["semantic_roles_raw_sha256"] = sha256(canonical_bytes(role_data)).hexdigest()
    index["semantic_roles_payload_sha256"] = digest(role_data)
    index["historical_reader_contexts"] = {key: value.digest
        for key, value in sorted(getattr(library, "_retained_reader_views", {}).items())}
    create_only(seed_root / "correction-import.json", canonical_bytes(index))
    seed_owner.read("correction-import.json")
    if _seed_root_id != "correction-seed" and _seed_root_id in all_roots and Path(all_roots[_seed_root_id]).resolve() != Path(seed_root).resolve():
        raise ParentInputProblem("correction_import_seed_namespace_collision")
    root_map = {**all_roots, _seed_root_id: seed_root}
    # Exact semantic members keep the role manifest small; source/delivery file
    # maps are fully bound by the imported manifest, never an inferred folder.
    role_refs = {"reconciled_research": (source_basis.refs[basis_prefix + relative + "guide-reconciled-research.json"],),
        "boundary": (source_basis.refs[basis_prefix + relative + "guide-basis-summary.json"],),
        "entries": (entries_ref, seed_owner.read("semantic-input-roles.json", member="entries")[1]),
        "original_evidence": (seed_ref,)}
    for role_name, filename in (("selection", "guide-selection.json"), ("selection_proposal", Path(selection_path).name),
        ("plan_proposal", "guide-plan-0.json"), ("prepared_plan", "prepared-guide-plan.json"),
        ("author_draft", Path(draft_path).name if draft_path else "absent"),
        ("prepared_draft", "absent"), ("review", Path(row.get("review", "absent")).name)):
        path = relative + filename
        if role_name == "prepared_draft" and row.get("prepared_draft"):
            path = row["prepared_draft"]
        if path in parent.refs:
            role_refs[role_name] = (parent.refs[path],)
    if original_selection is not None:
        role_refs["selection_proposal"] = (selection_root.read(selection_path, manifested=True, member="payload")[1],)
    if selection_ref is not None:
        role_refs["selection"] = (selection_ref,)
    for name, filename in (("plan_proposal", "guide-plan-0.json"), ("prepared_plan", "prepared-guide-plan.json")):
        if planning_refs[filename] is not None:
            role_refs[name] = (cast(GuideArtifactBinding, planning_refs[filename]),)
    if bundle and bundle.rank_dependencies:
        for role_name, field_name in (("plan_proposal", "plan_proposal"), ("prepared_plan", "prepared_plan"),
            ("author_draft", "author_draft"), ("prepared_draft", "prepared_draft"), ("page", "page"),
            ("review", "review_result")):
            role_refs[role_name] = (getattr(bundle.rank_dependencies, field_name),)
    if authoring is not None:
        assert saved_output is not None
        for role_name, reference in (("plan_proposal", authoring.plan_proposal), ("prepared_plan", authoring.prepared_plan),
                ("author_draft", authoring.draft), ("prepared_draft", saved_output.prepared_draft), ("page", saved_output.page)):
            role_refs[role_name] = (reference,)
    if retained_link_repair is not None:
        role_refs["author_draft"] += (seed_owner.read("semantic-input-roles.json", member="retained_link_repair")[1],)
    if row.get("page"):
        role_refs["page"] = (parent.read(row["page"], manifested=True)[1],)
    for role_name in ("source_reader", "capture_view", "registry", "source_actions", "source_deliveries", "candidate_inventory",
                      "questions", "child_metadata", "quest_universe", "story_decisions", "maps", "provider_proof", "offers",
                      "cast", "cast_proposal", "pending_rank", "rank_decision"):
        role_refs[role_name] = (seed_owner.read("semantic-input-roles.json", member=role_name)[1],)
    role_names = (*role_refs, *(role for role in ("page", "selection", "selection_proposal", "plan_proposal", "prepared_plan", "author_draft", "prepared_draft", "review") if role not in role_refs))
    roles = tuple(GuideCorrectionInputRole(role=cast(InputRole, name), artifacts=role_refs.get(name, ()),
        absence=None if name in role_refs else "not_yet_created") for name in role_names)
    loaded = LoadedCorrectionInputs(parent.path, parent.manifest["frozen"]["run_id"], parent.manifest_binding,
        page_id, depiction, root_map, roles,
        seed_root / "capture-input.json", source_binding, library, basis, entries, cast_proposal, children, selection, proposal,
        original_selection, plan_proposal, prepared_plan, raw_draft, draft_payload, bound, prepared, raw_review,
        source_review, review_packet, rank_delivery, map_proposals, provider_index, registry_state,
        digest(index), parent.manifest["frozen"]["campaign_id"],
        {phase.root.root_id + ":" + phase.path: phase.packet for phase in phases}, retained_link_repair,
        authoring_artifacts=authoring, authoring_reference=authoring_ref)
    from pipeline.research.guide_cast_role_return import qualify_loaded_cast_role_return
    from pipeline.research.guide_owner_inputs import (
        OwnerInputProducers,
        OwnerProviderArchive,
        OwnerSourceSegment,
        producer_created_at,
        qualify_loaded_owner_inputs,
        qualify_loaded_rank_component,
        qualify_loaded_source_coverage_return,
        validate_admitted_bundle,
    )
    role_component = qualify_loaded_cast_role_return(loaded) if bundle else None
    source_component = qualify_loaded_source_coverage_return(loaded) if bundle and role_component is None else None
    rank_component_handoff = qualify_loaded_rank_component(bundle, loaded) if bundle and role_component is None else None
    qualified_map_sources = validate_admitted_bundle(bundle, loaded, source_coverage_return=source_component,
        cast_role_return=role_component, rank_component_handoff=rank_component_handoff) if bundle else set()
    provenance_bundle = bundle
    if provenance_bundle is None:
        # The old adapter has already admitted these exact objects. Export its
        # explicit proof recipe; a new consumer need not infer its archive shape.
        retained_segments = []
        native_origins = {}
        if base is not None and extension is not None:
            assert origin is not None and extension_origin is not None
            retained_initial_ref = origin.read("source-view.json", manifested=True)[1]
            retained_segments = [OwnerSourceSegment(root_id=base.root_id,
                operations=base.manifest["source_operations"], start_view=base.manifest["base_view"],
                final_view=base.manifest["admitted_checkpoint_view"], journal_prefix="checkpoint/source-results/"),
                OwnerSourceSegment(root_id=extension.root_id, operations=extension.manifest["source_operations"],
                    start_view=extension.manifest["base_admitted_view"], final_view=extension.manifest["admitted_checkpoint_view"],
                    journal_prefix="source-results/")]
            native_origins = {base.root_id: origin.root_id, extension.root_id: extension_origin.root_id}
            parent_start = extension.manifest["admitted_checkpoint_view"]
        else:
            retained_initial_ref = parent.read("source-view.json", manifested=True)[1]
            parent_start = initial["source_view_ref"]
        own_phases = sorted((phase for phase in phases if phase.root is parent), key=producer_created_at)
        parent_operations = list(dict.fromkeys(action["operation_id"] for phase in own_phases
            for action in phase.artifact.get("source_reads", [])))
        retained_segments.append(OwnerSourceSegment(root_id=parent.root_id, operations=parent_operations,
            start_view=parent_start, final_view=view.digest))
        archive_root = "source-seed-" + loaded.parent_run_id
        exported_roots = {**loaded.artifact_roots, archive_root: seed_root}
        loaded = replace(loaded, artifact_roots=exported_roots)
        provenance_bundle = GuideOwnerInputBundle(parent_manifest=parent.manifest_binding, page_id=page_id,
            depiction_key=depiction, basis=basis, entries=entries, selection_proposal=proposal, selection=selection,
            producers=OwnerInputProducers(basis_root_id=source_basis.root_id, basis_prefix=basis_prefix,
                entries=entries_ref, roster_floor=floor_root.read(floor_path, manifested=True)[1] if entries.cast else None,
                cast=cast_root.read(cast_path, manifested=True)[1] if entries.cast else None,
                selection_proposal=parent.read(selection_path, manifested=True)[1] if proposal else None,
                selection=parent.read(relative + "guide-selection.json", manifested=True)[1] if selection else None,
                maps=map_producer_refs),
            initial_source_view=retained_initial_ref, source_segments=retained_segments,
            story_question_augmentation=story_question_augmentation,
            native_origins=native_origins,
            native_phases=[phase.root.read(phase.path, manifested=True)[1] for phase in phases],
            provider_archives=[OwnerProviderArchive(root_id=archive_root,
                directory=archive.directory.relative_to(seed_root).as_posix(), files=dict(archive.file_hashes))
                for archive in providers])
    own_phases = [phase for phase in phases if _page_owns_phase(phase, page_id,
        rank_derivation=bundle.rank_derivation if bundle else None, roots=roots)]
    owner = qualify_loaded_owner_inputs(loaded, own_phases, provenance=provenance_bundle,
        qualified_map_sources=qualified_map_sources, source_coverage_return=source_component, cast_role_return=role_component)
    from pipeline.research.guide_owner_inputs import qualified_protected_authoring_inputs

    protected, owner, current = qualified_protected_authoring_inputs(loaded, owner=owner, phases=own_phases,
        source_coverage_return=source_component, cast_role_return=role_component,
        rank_component_handoff=rank_component_handoff)
    result = replace(loaded, owner_inputs=owner, protected_authoring=protected,
        current_manuscript_qualification=current, artifact_roots=dict(owner.artifact_roots))
    if deferred_quality_plan:
        # V2 needs the authenticated current owner to rederive its public
        # selection and question references. Validate after that owner exists;
        # do not weaken V1 replay or trust serialized editorial hashes alone.
        from pipeline.research.guide_owner_inputs import qualified_loaded_planning_inputs

        qualified_loaded_planning_inputs(result)
    return result


def restore_parent_inputs(session: Any, loaded: LoadedCorrectionInputs) -> None:
    """Install exact retained data in a prepared child, not parent operations."""
    require_live_archive_access()
    if session.view.digest != loaded.source_bindings.capture_view_sha256:
        raise ParentInputProblem("child_seed_view_mismatch")
    if session.library.view_digest != loaded.source_bindings.reader_view_sha256:
        raise ParentInputProblem("child_seed_reader_mismatch")
    views = getattr(loaded.library, "_retained_reader_views", {})
    with session.store.verification_batch():
        for view in views.values():
            session.store.put_view(view)
    setattr(session.library, "_retained_reader_views", views)
    setattr(session.library, "_retained_readers", {})
    _restore_records(session.library, [row for row in loaded.library._records.values()])
    session.registry.restore_state(loaded.registry_state)
    session.retained_provider_index = loaded.provider_index


def retained_entry_offer_reread_leads(inputs: LoadedCorrectionInputs, request: GuideCorrectionRequest, *,
                                    library: Any, packet: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Offer exact retained proof read handles, without delivering source facts.

    Later parent reviews can acquire an offer after the entry snapshot froze.
    Its historical dependency IDs must be reread exactly; new reads in the final
    reader can legitimately issue different IDs for the same original fields.
    """
    index = getattr(inputs, "provider_index", None)
    if index is None or request.owner != "entries" or request.kind not in {"missing_entry", "source_universe_growth"}:
        return []
    from pipeline.research.guide_quest_offers import QuestOfferVariant, validate_offer_variant
    from pipeline.research.guide_stories import story_family_id

    allowed = {(item.target_key, item.field_name) for item in request.allowed_mutations}
    affected = set(request.affected_keys)
    quests = {quest.key: quest for quest in inputs.entries.quests}
    scoped = []
    for group in inputs.entries.story_decisions.groups if inputs.entries.story_decisions else ():
        if group.disposition != "major" or (group.key, "entries") not in allowed:
            continue
        for entry in group.entries:
            route = story_family_id(request.page_id, quests[group.identity_anchor_quest_key]) + "-" + entry.route_key
            if (not {entry.route_key, entry.quest_key} & affected or (route, "map_resolutions") not in allowed
                    or entry.giver_name is None):
                continue
            scoped.append((route, entry, entry_access_quest(entry, tuple(quests.values()))))
    available, offered = set(library._records), _offered(packet)[0]
    leads: dict[str, dict[str, Any]] = {}
    for action in index.actions:
        raw = action.result.get("binding")
        if (action.name != "inspect_quest_offer_variant" or action.result.get("status") not in {"accepted", "partial"}
                or not isinstance(raw, dict) or raw.get("status") != "qualified"):
            continue
        variant = QuestOfferVariant.model_validate(raw)
        routes = sorted(route for route, entry, quest in scoped if variant.document_id == quest.document_id
            and variant.quest_id in quest.observed_quest_ids and variant.giver_name == entry.giver_name
            and entry.offer_variant_id in {None, variant.id})
        dependencies = set(variant.evidence_ids)
        if not routes or not dependencies.issubset(available) or not dependencies - offered:
            continue
        # Reuse the retained action/delivery/raw verifier; a binding alone is
        # not authority. Normal principal/map validators still own acceptance.
        _, _, verified = index._action_proof(action, library)
        if verified is None:
            continue
        validate_offer_variant(library, verified, dependencies)
        lead = {"offer_variant_id": verified.id, "route_keys": routes,
            "external_coordinate_id": verified.external_coordinate_id,
            "omitted_evidence_ids": sorted(dependencies - offered),
            "dependency_count": len(dependencies),
            "note": "Verified retained proof read handles only. Use reread_evidence for these exact IDs; "
                    "they are not delivered facts or permission for new provider acquisition."}
        key = verified.id
        if key not in leads or canonical_bytes(lead) < canonical_bytes(leads[key]):
            leads[key] = lead
    return [leads[key] for key in sorted(leads)]


_RETAINED_SOURCE_SEAL = object()


@dataclass(frozen=True)
class RetainedEntrySourceResult:
    """Host-qualified completed source data, never an owning-story decision."""

    payload: EntrySourcePayload
    offered_evidence_ids: frozenset[str]
    original_records: tuple[dict[str, Any], ...]
    source_phase: GuideArtifactBinding
    phase_path: str
    artifact_roots: Mapping[str, Path]
    parent_import_sha256: str
    reader_view_sha256: str
    capture_view_sha256: str
    proof_receipt: dict[str, Any]
    _proof_sha256: str = field(repr=False)
    _seal: object = field(repr=False)


def load_retained_entry_source(inputs: LoadedCorrectionInputs, failed_child_root: Path,
                               retest: QualifiedImplementationRetest) -> RetainedEntrySourceResult:
    """Verify one completed source phase under an already qualified retest.

    The original input object is not changed. An independent temporary reader
    verifies actual delivered records using the original issue contexts; only
    restoration into the prepared new child installs those records.
    """
    from pipeline.research.guide_correction_runtime import QualifiedImplementationRetest

    if not isinstance(retest, QualifiedImplementationRetest):
        raise ParentInputProblem("retained_entry_source_qualified_retest_required")
    return _verify_retained_entry_source(inputs, failed_child_root, authority=retest.authority,
        artifact_roots=retest.artifact_roots, metadata=retest.metadata)


def _verify_retained_entry_source(inputs: LoadedCorrectionInputs, failed_child_root: Path, *,
        authority: Any, artifact_roots: Mapping[str, Path], metadata: Mapping[str, Any]) -> RetainedEntrySourceResult:
    """Shared static proof verification; grants no execution window or claim."""
    from pipeline.ai.codex_research_client import parse_exec_jsonl, validate_action
    from pipeline.evaluation.evidence import verify_original_records
    from pipeline.evaluation.source_headers import admit_originals

    def require(condition: bool, reason: str) -> None:
        if not condition:
            raise ParentInputProblem("retained_entry_source_" + reason)

    roots = dict(artifact_roots)
    require(metadata.get("authority_sha256") == digest(authority.model_dump(mode="json")), "authority_changed")
    old = parse_correction_request_json(canonical_bytes(verify_artifact_binding(authority.original_request, roots).value))
    claim = verify_artifact_binding(authority.original_claim, roots).value
    failed_child_root = archive_identity_path(Path(failed_child_root))
    require(authority.terminal_manifest.path == "run-manifest.json" and authority.terminal_manifest.json_member is None
        and archive_identity_path(Path(roots[authority.terminal_manifest.root_id])) == failed_child_root
        and archive_identity_path(Path(old.execution.output_path)) == failed_child_root, "child_root_mismatch")
    require(old.parent_run_id == inputs.parent_run_id and old.parent_manifest == inputs.parent_manifest
        and old.page_id == inputs.page_id and old.depiction_key == inputs.depiction_key
        and old.sources == inputs.source_bindings and old.owner == "entries", "parent_page_or_sources_changed")
    old_hash = digest(old.model_dump(mode="json"))
    require(metadata.get("original_request_sha256") == old_hash
        and metadata.get("original_child_run_id") == old.execution.child_run_id
        and claim["binding"]["request_sha256"] == old_hash, "original_claim_changed")
    child = _Root(authority.terminal_manifest.root_id, failed_child_root)
    require(child.manifest_binding.raw_sha256 == authority.terminal_manifest.raw_sha256, "terminal_manifest_changed")
    lineage = child.manifest["frozen"].get("guide_correction_lineage", {})
    require(lineage.get("request_sha256") == old_hash and lineage.get("claim_sha256") == digest(claim)
        and lineage.get("parent_run_id") == inputs.parent_run_id and lineage.get("page_id") == inputs.page_id
        and lineage.get("parent_manifest_raw_sha256") == inputs.parent_manifest.raw_sha256,
        "child_lineage_changed")
    verify_artifact_binding(authority.terminal_manifest, roots)
    for binding in (*authority.source_artifacts, *authority.native_artifacts):
        verify_artifact_binding(binding, roots)
    phase_path = f"editorial/{inputs.page_id}/correction-entry-sources.json"
    phase = _completed_phase(child, phase_path)
    require(phase.artifact["header"].get("subject_id") == inputs.page_id
        and phase.packet.get("subject", {}).get("id") == inputs.page_id
        and phase.packet.get("depiction_key") == inputs.depiction_key
        and phase.packet.get("correction_request", {}).get("request_sha256") == old_hash,
        "phase_owner_changed")
    resolution = resolve_phase_documents(child, phase.artifact)
    require(resolution.reader_view_digest == inputs.source_bindings.reader_view_sha256
        and resolution.source_view.digest == inputs.source_bindings.capture_view_sha256, "reader_changed")
    payload = EntrySourcePayload.model_validate(phase.artifact["payload"])
    old_questions = {q.key: q.model_dump(mode="json") for q in inputs.entries.source_questions}
    prior_questions = [Question.model_validate(q) for q in phase.packet.get("prior_source_questions", [])]
    new_questions = {q.key: q.model_dump(mode="json") for q in payload.questions}
    require(len(prior_questions) == len(old_questions)
        and {q.key: q.model_dump(mode="json") for q in prior_questions} == old_questions
        and len(new_questions) == len(payload.questions)
        and all(new_questions.get(key) == value for key, value in old_questions.items()), "old_question_changed")
    require(not payload.candidates and not payload.coverage, "another_inventory_changed")
    if inputs.entries.story_decisions is None:
        raise ParentInputProblem("retained_entry_source_parent_partition_missing")
    require(phase.packet.get("frozen_story_decisions_sha256") == digest(inputs.entries.story_decisions.model_dump(mode="json"))
        and phase.packet.get("frozen_candidate_inventory_sha256") == digest(
            (inputs.entries.candidate_inventory or inputs.basis.inventory).model_dump(mode="json")), "owner_inputs_changed")
    operation = phase.artifact["header"]["model_operation_id"]
    native_request = child.read(f"model-operations/{operation}/codex-request.json")[0]
    native_receipt = child.read(f"model-operations/{operation}/codex-response-receipt.json")[0]
    raw_action, _, _ = parse_exec_jsonl(base64.b64decode(native_receipt["stdout_base64"], validate=True))
    action = validate_action(raw_action, native_request["host_request"])
    require(action["name"] == "submit_entry_sources" and action["arguments"] == phase.artifact["payload"]
        and json.loads(base64.b64decode(native_receipt["final_base64"], validate=True)) == raw_action,
        "native_payload_changed")
    rows = _rows(phase.packet)
    action_proofs = []
    selected_journals = {f"sources/results/{action['operation_id']}.json" for action in phase.artifact.get("source_reads", [])}
    actual_journals = {path.relative_to(child.path).as_posix() for path in archive_glob(child.path / "sources/results", "*.json")}
    require(selected_journals == actual_journals, "unselected_source_action")
    for source_action in phase.artifact.get("source_reads", []):
        require(source_action["name"] in {"read_source", "read_context", "reread_evidence"}, "new_discovery_not_reusable")
        receipt, result, provenance = _journal(child, phase, source_action)
        require(receipt["before_view"] == receipt["after_view"] == inputs.source_bindings.capture_view_sha256
            and receipt["before_registry"] == digest(receipt["registry_state"]) == inputs.source_bindings.registry_sha256
            and not receipt["candidates"], "source_or_registry_grew")
        rows.extend(_rows(result))  # only actual delivered output, never all issued journal records
        action_proofs.append({"operation_id": source_action["operation_id"], "name": source_action["name"],
            "result_status": result.get("status"), "issued_record_count": len(receipt["issued_records"]),
            "provenance": provenance})
    store = _ConfinedCaptureStore(child.path / "sources/objects")
    with store.verification_batch():
        reader = CaptureLibrary(store, resolution.source_view,
            bindings={key: CaptureBinding.model_validate(value) for key, value in inputs.library.manifest()["bindings"].items()})
        setattr(reader, "_retained_reader_views", dict(getattr(inputs.library, "_retained_reader_views", {})))
        _restore_records(reader, rows)
        records = tuple({**reader.record(eid), "pointer": reader.pointer_for(eid)} for eid in sorted(phase.delivered))
        originals = admit_originals(verify_original_records(list(records), capture_store=store, source_view=resolution.source_view,
            delivery_status="full_delivery_verified"), resolution.source_view, documents=resolution.documents)
    qualified = frozenset(row.id for row in originals if row.eligible_for_factual_pass)
    require(not (referenced_evidence(payload) - qualified), "payload_has_unqualified_evidence")
    records = tuple({**row, **({"pointer": row["pointer"].model_dump(mode="json")} if row.get("pointer") else {})}
                    for row in records)
    bindings = tuple({binding.model_dump_json(): binding for binding in (
        authority.original_claim, authority.original_request, authority.terminal_manifest,
        *authority.source_artifacts, *authority.native_artifacts, *child.refs.values())}.values())
    proof = {"schema_version": "retained_entry_source_reuse.v1", "parent_import_sha256": inputs.import_sha256,
        "parent_manifest": inputs.parent_manifest.model_dump(mode="json"), "page_id": inputs.page_id,
        "original_child_run_id": old.execution.child_run_id, "original_request_sha256": old_hash,
        "retest_authority_sha256": metadata["authority_sha256"],
        "artifact_roots": {key: str(archive_identity_path(Path(path))) for key, path in roots.items()},
        "artifacts": [binding.model_dump(mode="json") for binding in bindings],
        "source_phase": child.refs[phase_path].model_dump(mode="json"), "payload_sha256": digest(payload.model_dump(mode="json")),
        "original_records_sha256": digest(records), "offered_evidence_ids": sorted(qualified),
        "original_question_count": len(old_questions), "retained_question_count": len(payload.questions),
        "reader_view_sha256": resolution.reader_view_digest, "capture_view_sha256": resolution.source_view.digest,
        "actual_native_delivery": "verified_request_prefix", "source_actions": action_proofs,
        "new_native_calls": 0, "new_source_operations": 0, "new_discovery": False, "owner_decision_reused": False}
    return RetainedEntrySourceResult(payload, qualified, records, child.refs[phase_path], phase_path, roots,
        inputs.import_sha256, resolution.reader_view_digest, resolution.source_view.digest, proof, digest(proof), _RETAINED_SOURCE_SEAL)


def load_cycle_entry_source(inputs: LoadedCorrectionInputs, cycle: Any) -> RetainedEntrySourceResult:
    """Reverify an explicitly bound historical checkpoint, without reviving it.

    The earlier retest authority is read only as historical proof. Its expired
    window never authorizes this new execution; the separate cycle claim does.
    """
    from pipeline.research.guide_correction_cycle import QualifiedDevelopmentCycle

    if not isinstance(cycle, QualifiedDevelopmentCycle):
        raise ParentInputProblem("cycle_entry_source_qualified_cycle_required")
    return _verify_cycle_entry_source(inputs, authority=cycle.authority,
        artifact_roots=cycle.artifact_roots, metadata=cycle.metadata)


def _verify_cycle_entry_source(inputs: LoadedCorrectionInputs, *, authority: Any,
        artifact_roots: Mapping[str, Path], metadata: Mapping[str, Any]) -> RetainedEntrySourceResult:
    """Verify archived source proof without granting a window or retry token."""
    from pipeline.research.guide_correction_runtime import ImplementationRetestAuthority
    from pipeline.research.results import read_research_result

    def require(condition: bool, reason: str) -> None:
        if not condition:
            raise ParentInputProblem("cycle_entry_source_" + reason)

    require(metadata.get("authority_sha256") == digest(authority.model_dump(mode="json")), "authority_changed")
    checkpoint_binding = authority.retained_source_checkpoint
    require(checkpoint_binding is not None, "checkpoint_required")
    checkpoint = verify_artifact_binding(checkpoint_binding, artifact_roots).value
    prior_root = archive_identity_path(Path(artifact_roots[checkpoint_binding.root_id]))
    # Cold validation binds the exact historical authority, lineage and receipt.
    read_research_result(prior_root)
    child = _Root("cycle-checkpoint", prior_root)
    historical_metadata = child.manifest["frozen"].get("guide_implementation_retest")
    require(isinstance(historical_metadata, dict) and historical_metadata.get("schema_version") == "qualified_implementation_retest.v1",
        "historical_retest_required")
    authority_path = "correction/implementation-retest-authority.json"
    authority = ImplementationRetestAuthority.model_validate_json(canonical_bytes(child.read(authority_path)[0]))
    require(digest(authority.model_dump(mode="json")) == historical_metadata.get("authority_sha256"), "historical_authority_changed")
    roots = {key: Path(path) for key, path in checkpoint["artifact_roots"].items()}
    original = verify_artifact_binding(authority.original_request, roots).value
    old = parse_correction_request_json(canonical_bytes(original))
    result = _verify_retained_entry_source(inputs, Path(old.execution.output_path), authority=authority,
        artifact_roots=roots, metadata=historical_metadata)
    require(result.proof_receipt == checkpoint, "checkpoint_proof_changed")
    # Historical and new requests legitimately use e.g. "authorization" for
    # different directories. Keep the complete historical namespace untouched;
    # import only this one already-verified checkpoint under a fresh alias.
    alias = "cycle-checkpoint-artifact"
    require(alias not in result.artifact_roots, "root_collision")
    combined_roots = {**result.artifact_roots, alias: prior_root}
    checkpoint_ref = checkpoint_binding.model_copy(update={"root_id": alias})
    proof = {**result.proof_receipt,
        "development_cycle_authority_sha256": metadata["authority_sha256"],
        "checkpoint": checkpoint_ref.model_dump(mode="json"),
        "artifact_roots": {key: str(archive_identity_path(Path(value))) for key, value in combined_roots.items()},
        "artifacts": [*result.proof_receipt["artifacts"], checkpoint_ref.model_dump(mode="json")]}
    return replace(result, artifact_roots=combined_roots, proof_receipt=proof, _proof_sha256=digest(proof))


def load_cycle_retest_entry_source(inputs: LoadedCorrectionInputs, retest: QualifiedImplementationRetest) -> RetainedEntrySourceResult:
    """Inherit the authenticated cycle's source checkpoint for one exact retest."""
    from pipeline.research.guide_correction_cycle import DevelopmentCycleAuthority
    from pipeline.research.guide_correction_runtime import QualifiedImplementationRetest
    from pipeline.research.results import read_research_result

    if not isinstance(retest, QualifiedImplementationRetest):
        raise ParentInputProblem("cycle_retest_source_qualified_retest_required")
    if retest.metadata.get("authority_sha256") != digest(retest.authority.model_dump(mode="json")):
        raise ParentInputProblem("cycle_retest_source_authority_changed")
    request = parse_correction_request_json(canonical_bytes(
        verify_artifact_binding(retest.authority.original_request, retest.artifact_roots).value))
    if retest.metadata.get("original_request_sha256") != digest(request.model_dump(mode="json")):
        raise ParentInputProblem("cycle_retest_source_request_changed")
    root = archive_identity_path(Path(request.execution.output_path))
    read_research_result(root)
    child = _Root("cycle-retest-source", root)
    if verify_artifact_binding(retest.authority.terminal_manifest, retest.artifact_roots).value != child.manifest:
        raise ParentInputProblem("cycle_retest_source_terminal_changed")
    metadata = child.manifest["frozen"].get("guide_development_cycle")
    if not isinstance(metadata, dict) or retest.metadata.get("inherited_development_cycle") != metadata:
        raise ParentInputProblem("cycle_retest_source_cycle_changed")
    authority = DevelopmentCycleAuthority.model_validate_json(canonical_bytes(
        child.read("correction/development-cycle-authority.json", manifested=True)[0]))
    accounting = child.read("correction/development-cycle-accounting.json", manifested=True)[0]
    if (accounting != metadata or digest(authority.model_dump(mode="json")) != metadata.get("authority_sha256")
            or authority.new_request_sha256 != digest(request.model_dump(mode="json"))):
        raise ParentInputProblem("cycle_retest_source_archived_authority_changed")
    proof = child.read("correction/retained-entry-source-reuse.json", manifested=True)[0]
    checkpoint = authority.retained_source_checkpoint
    if checkpoint is None or proof.get("development_cycle_authority_sha256") != metadata["authority_sha256"]:
        raise ParentInputProblem("cycle_retest_source_checkpoint_changed")
    supplied = GuideArtifactBinding.model_validate(proof["checkpoint"])
    if supplied.model_copy(update={"root_id": checkpoint.root_id}) != checkpoint:
        raise ParentInputProblem("cycle_retest_source_checkpoint_changed")
    roots = {key: Path(value) for key, value in proof["artifact_roots"].items()}
    roots[checkpoint.root_id] = roots[supplied.root_id]
    result = _verify_cycle_entry_source(inputs, authority=authority, artifact_roots=roots, metadata=metadata)
    if result.proof_receipt != proof:
        raise ParentInputProblem("cycle_retest_source_proof_changed")
    return result


def _validate_retained_source_result(result: RetainedEntrySourceResult) -> None:
    if (not isinstance(result, RetainedEntrySourceResult) or result._seal is not _RETAINED_SOURCE_SEAL
            or digest(result.proof_receipt) != result._proof_sha256
            or digest(result.payload.model_dump(mode="json")) != result.proof_receipt["payload_sha256"]
            or digest(result.original_records) != result.proof_receipt["original_records_sha256"]
            or sorted(result.offered_evidence_ids) != result.proof_receipt["offered_evidence_ids"]):
        raise ParentInputProblem("retained_entry_source_host_result_changed")


def restore_retained_entry_source(session: Any, result: RetainedEntrySourceResult, *, inputs: LoadedCorrectionInputs) -> None:
    """Restore only authenticated data in a prepared child; retain no old ops."""
    _validate_retained_source_result(result)
    if (result.parent_import_sha256 != inputs.import_sha256 or result.proof_receipt["page_id"] != inputs.page_id
            or session.library.view_digest != result.reader_view_sha256
            or result.reader_view_sha256 != inputs.source_bindings.reader_view_sha256
            or session.view.digest != result.capture_view_sha256
            or result.capture_view_sha256 != inputs.source_bindings.capture_view_sha256
            or {key: str(archive_identity_path(Path(path))) for key, path in result.artifact_roots.items()} != result.proof_receipt["artifact_roots"]):
        raise ParentInputProblem("retained_entry_source_child_or_parent_changed")
    for value in result.proof_receipt["artifacts"]:
        verify_artifact_binding(GuideArtifactBinding.model_validate(value), result.artifact_roots)
    _restore_records(session.library, list(result.original_records))


def validate_retained_map_audit_context(request: GuideCorrectionRequest, result: RetainedEntrySourceResult, *,
        before_view: SourceView, registry_sha256: str) -> None:
    """Check the source capability before map work, independent of retry kind."""
    _validate_retained_source_result(result)
    proof = result.proof_receipt
    if (request.owner != "entries" or request.kind not in {"missing_entry", "source_universe_growth"}
            or proof["page_id"] != request.page_id
            or proof["parent_manifest"] != request.parent_manifest.model_dump(mode="json")
            or result.parent_import_sha256 != proof["parent_import_sha256"]
            or result.reader_view_sha256 != proof.get("reader_view_sha256")
            or result.capture_view_sha256 != proof.get("capture_view_sha256")
            or result.reader_view_sha256 != request.sources.reader_view_sha256
            or result.capture_view_sha256 != request.sources.capture_view_sha256
            or before_view.digest != result.capture_view_sha256
            or registry_sha256 != request.sources.registry_sha256):
        raise ParentInputProblem("retained_map_audit_source_context_changed")


def audit_correction_map_sources(session: Any, *, phase_path: str, before_view: SourceView,
                            pending: Mapping[str, tuple[StoryGroup, StoryEntry]],
                            quests: Sequence[QuestObservation],
                            retained_source: RetainedEntrySourceResult | None = None,
                            before_registry_sha256: str | None = None,
                            _legacy_retest_receipt: bool = False) -> dict[str, Any]:
    """Audit actual map actions and deliveries without fetching.

    Ordinary map research keeps its existing acquisition/registration rights.
    A retained source capability additionally keeps its narrower read/provider
    scope: new provider proof must bind the exact authorized quest/giver route.
    """
    from pipeline.research.guide_quest_fields import validate_quest_start_identity
    from pipeline.research.guide_quest_offers import validate_offer_anchor
    from pipeline.research.tools import validate_npc_coordinate_identity

    def require(condition: bool, reason: str) -> None:
        if not condition:
            raise ParentInputProblem("retest_map_sources_" + reason)

    child = _Root("child", session.directory.parent)
    strict_source_scope = retained_source is not None or _legacy_retest_receipt
    require(strict_source_scope or before_registry_sha256 is not None, "initial_registry_required")
    request = parse_correction_request_json(canonical_bytes(child.read("correction/request.json", manifested=True)[0]))
    if _legacy_retest_receipt and retained_source is None:
        # Historical callers retain their original contract and receipt shape.
        require(child.manifest["frozen"].get("guide_implementation_retest", {}).get("schema_version")
            == "qualified_implementation_retest.v1", "retest_required")
    elif retained_source is not None:
        validate_retained_map_audit_context(request, retained_source, before_view=before_view,
            registry_sha256=digest(session.registry.export_state()))
        checkpoint, checkpoint_ref = child.read("correction/retained-entry-source-reuse.json", manifested=True)
        require(checkpoint == retained_source.proof_receipt, "source_checkpoint_changed")
    lineage = child.manifest["frozen"].get("guide_correction_lineage", {})
    require(child.manifest["frozen"].get("run_id") == request.execution.child_run_id
        and archive_identity_path(Path(request.execution.output_path)) == child.path
        and lineage.get("request_sha256") == digest(request.model_dump(mode="json"))
        and lineage.get("page_id") == request.page_id
        and lineage.get("parent_manifest_raw_sha256") == request.parent_manifest.raw_sha256,
        "current_owner_request_changed")
    allowed_routes = {item.target_key for item in request.allowed_mutations if item.field_name == "map_resolutions"}
    require(bool(pending) and set(pending).issubset(allowed_routes), "unlisted_route")
    anchors: list[dict[str, Any]] = []
    for route, (_, entry) in pending.items():
        quest = entry_access_quest(entry, quests)
        offer = selected_offer_variant(quest, entry)
        anchors.append({"route": route, "document_id": quest.document_id,
            "quest_id": offer.quest_id if offer else quest.quest_id,
            "giver": entry.giver_name, "npc_id": offer.npc_id if offer else None,
            "contact": entry.opening_contact.contact_name if entry.opening_contact else None,
            "contact_document": entry.opening_contact.contact_document_id if entry.opening_contact else None})
    phase = _completed_phase(child, phase_path)
    require(phase.artifact["header"].get("subject_id") == request.page_id, "wrong_page")
    dependency_keys = {q.key for _, entry in pending.values() for q in entry_dependency_quests(entry, quests)}
    packet_quests = {q["key"]: q for q in phase.packet["quest_observations"]}
    require(len(packet_quests) == len(phase.packet["quest_observations"])
        and packet_quests == {q.key: q.model_dump(mode="json") for q in quests if q.key in dependency_keys}
        and phase.packet["principal_routes"] == [{"key": key, "entry": entry.model_dump(mode="json")}
            for key, (_, entry) in pending.items()]
        and phase.packet.get("depiction_key") == request.depiction_key, "map_owner_baseline_changed")
    readonly = {"search_sources", "read_source", "read_context", "list_source_links", "source_fields", "find_in_source",
        "version_signals", "quest_structure", "reread_evidence", "inspect_quest_fields", "inspect_roster",
        "inspect_story_structure", "inspect_media"}
    providers = {"inspect_npc_coordinates", "inspect_quest_start_coordinates", "inspect_quest_offer_variant"}
    offered = set(_offered(phase.packet)[0])
    current, permitted = before_view.digest, set(before_view.capture_digests)
    registry = before_registry_sha256 or digest(session.registry.export_state())
    initial_registry = registry
    provider_actions, details = [], []
    with session.store.verification_batch():
        for source_action in phase.artifact.get("source_reads", []):
            name, args = source_action["name"], source_action["arguments"]
            require(not strict_source_scope or name in readonly | providers, "unrelated_acquisition")
            receipt, delivered, provenance = _journal(child, phase, source_action)
            require(receipt["before_view"] == current and receipt["before_registry"] == registry,
                "source_chain_changed")
            after_registry = digest(receipt["registry_state"])
            require(not strict_source_scope or after_registry == registry, "source_chain_changed")
            before, after = session.store.get_view(current), session.store.get_view(receipt["after_view"])
            require(after.capture_digests[:len(before.capture_digests)] == before.capture_digests
                and after.legacy_resolvers == before.legacy_resolvers
                and after.interpretation_policy_version == before.interpretation_policy_version, "view_regressed")
            new = set(after.capture_digests) - set(before.capture_digests)
            matching: list[str] = []
            if name == "inspect_npc_coordinates":
                giver = validate_npc_coordinate_identity(session.library, args, offered)
                matching = [item["route"] for item in anchors if (
                    (item["giver"] and giver.casefold() == item["giver"].casefold()
                     and (item["npc_id"] is None or item["npc_id"] == args["npc_id"]))
                    or (item["contact"] and giver.casefold() == item["contact"].casefold()
                        and item["contact_document"] == args["document_id"]))]
                require(not strict_source_scope or not new, "npc_lookup_changed_capture_view")
            elif name in {"inspect_quest_start_coordinates", "inspect_quest_offer_variant"}:
                if name == "inspect_quest_start_coordinates":
                    validate_quest_start_identity(session.library, args, offered)
                else:
                    validate_offer_anchor(session.library, args, offered)
                returned_npc = ((receipt["result"].get("binding") or {}).get("npc_id")
                    if name == "inspect_quest_offer_variant" else (receipt["result"].get("quest_start") or {}).get("npc_id"))
                matching = [item["route"] for item in anchors if item["quest_id"] is not None
                    and item["quest_id"] == args["quest_id"] and item["document_id"] == args["document_id"]
                    and item["giver"] and item["giver"].casefold() == args["giver_name"].casefold()
                    and (item["npc_id"] is None or returned_npc is None or item["npc_id"] == returned_npc)]
                bound_capture = (receipt["result"].get("binding") or {}).get("capture_digest")
                require(not strict_source_scope or not new
                    or name == "inspect_quest_offer_variant" and new == {bound_capture}, "unbound_provider_capture")
            else:
                require(not strict_source_scope or not new, "read_action_acquired_source")
                if strict_source_scope and args.get("document_id"):
                    require(session.library.documents[args["document_id"]]["capture_digest"] in permitted,
                            "read_outside_map_source_scope")
            if name in providers:
                require(not strict_source_scope or bool(matching), "unanchored_provider_request")
                provider_actions.append(RetainedSourceAction(source_action["operation_id"], name, args,
                    receipt["result"], frozenset(offered), provenance))
            permitted.update(new)
            for row in _rows(delivered):
                require(session.library.documents[row["document_id"]]["capture_digest"] in permitted,
                        "delivered_source_outside_map_scope")
            details.append({"operation_id": source_action["operation_id"], "name": name,
                "matching_routes": sorted(matching), "new_capture_digests": sorted(new), "provenance": provenance})
            offered.update(_offered(delivered)[0])
            current = after.digest
            registry = after_registry
        require(current == session.view.digest and permitted == set(session.view.capture_digests), "unexplained_source_growth")
        require(registry == digest(session.registry.export_state()), "unexplained_registry_growth")
        if provider_actions:
            directory = session.directory / "coordinates"
            files = {path.relative_to(directory).as_posix(): child.bytes(path.relative_to(child.path).as_posix())[1]
                for path in archive_glob(directory, "**/*") if archive_is_file(path)
                and (path.name == "policy.json" or path.parent.name in {"raw", "operations"})}
            RetainedProviderIndex((RetainedProviderArchive(directory, files),), provider_actions, session.library)
    result = {"schema_version": "implementation_retest_map_sources.v1", "page_id": request.page_id,
        "phase": child.refs[phase_path].model_dump(mode="json"), "source_root": str(child.path),
        "authorized_routes": sorted(pending), "before_capture_view_sha256": before_view.digest,
        "after_capture_view_sha256": session.view.digest, "after_reader_view_sha256": session.library.view_digest,
        "actions": details, "new_capture_digests": sorted(set(session.view.capture_digests) - set(before_view.capture_digests)),
        "new_native_calls_by_audit": 0, "new_source_operations_by_audit": 0, "owner_approval": False}
    if not _legacy_retest_receipt:
        result.update(schema_version="guide_correction_map_sources.v2",
            request=child.refs["correction/request.json"].model_dump(mode="json"),
            before_reader_view_sha256=reader_view_digest(before_view.digest, {
                key: value for key, value in session.library.manifest()["bindings"].items()
                if key in before_view.capture_digests}),
            child_manifest=child.manifest_binding.model_dump(mode="json"),
            child_manifest_raw_sha256=child.manifest_binding.raw_sha256,
            request_sha256=digest(request.model_dump(mode="json")),
            before_registry_sha256=initial_registry, after_registry_sha256=registry)
        if retained_source is not None:
            result["source_checkpoint"] = checkpoint_ref.model_dump(mode="json")
    return result


def audit_retest_map_sources(session: Any, *, phase_path: str, before_view: SourceView,
        pending: Mapping[str, tuple[StoryGroup, StoryEntry]], quests: Sequence[QuestObservation],
        retained_source: RetainedEntrySourceResult | None = None) -> dict[str, Any]:
    """Compatibility name; new callers audit a retained capability, not a kind."""
    return audit_correction_map_sources(session, phase_path=phase_path, before_view=before_view,
        pending=pending, quests=quests, retained_source=retained_source,
        _legacy_retest_receipt=retained_source is None)


def _restore_saved_map_audit(child_root: Path) -> Any:
    """Rebuild the real map audit from an immutable terminal archive, read-only.

    This verifies archived authority attribution and reconstructs a genuine
    retained-source capability. It grants no execution window or retry claim.
    """
    from types import SimpleNamespace

    from pipeline.research.guide_correction_cycle import DevelopmentCycleAuthority
    from pipeline.research.guide_models import GuideCandidateInventory
    from pipeline.research.results import read_research_result

    child = _Root("child", child_root)
    read_research_result(child.path)
    request = parse_correction_request_json(canonical_bytes(child.read("correction/request.json", manifested=True)[0]))
    metadata = child.manifest["frozen"].get("guide_development_cycle")
    if not isinstance(metadata, dict):
        raise ParentInputProblem("saved_map_audit_development_cycle_required")
    authority = DevelopmentCycleAuthority.model_validate_json(canonical_bytes(
        child.read("correction/development-cycle-authority.json", manifested=True)[0]))
    accounting = child.read("correction/development-cycle-accounting.json", manifested=True)[0]
    if (accounting != metadata or digest(authority.model_dump(mode="json")) != metadata.get("authority_sha256")
            or authority.new_request_sha256 != digest(request.model_dump(mode="json"))):
        raise ParentInputProblem("saved_map_audit_authority_changed")
    proof = child.read("correction/retained-entry-source-reuse.json", manifested=True)[0]
    roots = {key: Path(value) for key, value in proof["artifact_roots"].items()}
    checkpoint = authority.retained_source_checkpoint
    if checkpoint is None or proof.get("development_cycle_authority_sha256") != metadata["authority_sha256"]:
        raise ParentInputProblem("saved_map_audit_source_checkpoint_changed")
    archived_checkpoint = GuideArtifactBinding.model_validate(proof["checkpoint"])
    if archived_checkpoint.model_copy(update={"root_id": checkpoint.root_id}) != checkpoint:
        raise ParentInputProblem("saved_map_audit_source_checkpoint_changed")
    roots[checkpoint.root_id] = roots[archived_checkpoint.root_id]
    imported = child.read("correction/import.json", manifested=True)[0]
    if (imported["inputs"] != [r.model_dump(mode="json") for r in request.inputs]
            or imported["sources"] != request.sources.model_dump(mode="json")):
        raise ParentInputProblem("saved_map_audit_import_changed")
    roles = {r.role: r for r in request.inputs}

    def role_value(name: InputRole) -> Any:
        bindings = roles[name].artifacts
        binding = next((b for b in bindings if b.json_member == name), bindings[-1])
        return verify_artifact_binding(binding, roots).value

    store = _ConfinedCaptureStore(child.path / "sources/objects")
    initial_reader = role_value("source_reader")
    before_view = store.get_view(request.sources.capture_view_sha256)
    # The static retained-source verifier below constructs and checks its own
    # real library. Here it needs only the exact, artifact-bound reader metadata;
    # constructing another complete copy would repeat the expensive same work.
    initial = SimpleNamespace(manifest=lambda: initial_reader,
        view_digest=reader_view_digest(before_view.digest, initial_reader["bindings"]))
    if initial.view_digest != request.sources.reader_view_sha256:
        raise ParentInputProblem("saved_map_audit_initial_reader_changed")

    def retain_readers(library: Any) -> None:
        bindings = library.manifest()["bindings"]
        views = {}
        with store.verification_batch():
            for path in archive_glob(store.root / "views", "*/*.json"):
                view = store.get_view(path.stem)
                if set(view.capture_digests).issubset(bindings):
                    reader = reader_view_digest(view.digest, {key: bindings[key] for key in view.capture_digests})
                    views[reader] = view
        setattr(library, "_retained_reader_views", views)
        setattr(library, "_retained_readers", {})

    retain_readers(initial)
    entries = TypeAdapter(GuideEntries).validate_json(canonical_bytes(role_value("entries")))
    inputs = cast(LoadedCorrectionInputs, SimpleNamespace(parent_run_id=request.parent_run_id,
        parent_manifest=request.parent_manifest, page_id=request.page_id, depiction_key=request.depiction_key,
        source_bindings=request.sources, entries=entries, library=initial, import_sha256=imported["import_sha256"],
        basis=SimpleNamespace(inventory=GuideCandidateInventory.model_validate_json(canonical_bytes(role_value("candidate_inventory"))))))
    retained = _verify_cycle_entry_source(inputs, authority=authority, artifact_roots=roots, metadata=metadata)
    if retained.proof_receipt != proof:
        raise ParentInputProblem("saved_map_audit_retained_proof_changed")
    phase_path = f"editorial/{request.page_id}/correction-entry-maps.json"
    phase = _completed_phase(child, phase_path)
    resolution = resolve_phase_documents(child, phase.artifact)
    after_reader = child.read("correction/source-return.json", manifested=True)[0]["result_reader"]
    library = CaptureLibrary(store, resolution.source_view,
        bindings={key: CaptureBinding.model_validate(value) for key, value in after_reader["bindings"].items()})
    if library.view_digest != resolution.reader_view_digest or library.view_digest != after_reader["view_digest"]:
        raise ParentInputProblem("saved_map_audit_final_reader_changed")
    retain_readers(library)
    rows = [*retained.original_records, *_rows(phase.packet)]
    for action in phase.artifact.get("source_reads", []):
        _, delivered, _ = _journal(child, phase, action)
        rows.extend(_rows(delivered))
    _restore_records(library, rows)
    registry = role_value("registry")
    session = SimpleNamespace(directory=child.path / "sources", store=store, library=library,
        view=resolution.source_view, registry=SimpleNamespace(export_state=lambda: registry))
    quests = [QuestObservation.model_validate_json(canonical_bytes(q)) for q in phase.packet["quest_observations"]]
    story_path = f"editorial/{request.page_id}/correction-entry-decision.json"
    story = _completed_phase(child, story_path)
    decisions = StoryDecisionPayload.model_validate_json(canonical_bytes(story.artifact["payload"]))
    pending = {}
    for row in phase.packet["principal_routes"]:
        entry = StoryEntry.model_validate_json(canonical_bytes(row["entry"]))
        groups = [g for g in decisions.groups if entry in g.entries]
        if len(groups) != 1:
            raise ParentInputProblem("saved_map_audit_principal_group_changed")
        pending[row["key"]] = (groups[0], entry)
    return SimpleNamespace(child=child, request=request, session=session, inputs=inputs, retained=retained,
        phase=phase, phase_path=phase_path, before_view=before_view, pending=pending, quests=quests,
        story=story, story_path=story_path, decisions=decisions)


def audit_saved_correction_maps(child_root: Path) -> dict[str, Any]:
    """Recompute the full archived map audit without fetching or granting retry."""
    return _audit_restored_correction_maps(_restore_saved_map_audit(child_root))


def _audit_restored_correction_maps(saved: Any) -> dict[str, Any]:
    """Shared exact assembly for the archive reader and bounded offline replay."""
    result = audit_retest_map_sources(saved.session, phase_path=saved.phase_path, before_view=saved.before_view,
        pending=saved.pending, quests=saved.quests, retained_source=saved.retained)
    result["story_phase"] = saved.child.refs[saved.story_path].model_dump(mode="json")
    result["execution_authority"] = saved.child.refs["correction/development-cycle-authority.json"].model_dump(mode="json")
    result["execution_accounting"] = saved.child.refs["correction/development-cycle-accounting.json"].model_dump(mode="json")
    return result


def load_accepted_component_inputs(parent_root: Path, page_id: str, *, seed_root: Path,
        lineage_roots: Mapping[str, Path] | None, work_scope: Any) -> LoadedCorrectionInputs:
    """Load an exact saved owner, or qualify one retained-owner/current-selector boundary.

    The fallback is only a terminal V3 selection continuation. It authenticates
    the old accepted owner and the actual current native selector, then declares
    their host-normalized combination to the ordinary importer. No native file
    or parent manifest is changed, and no whole-owner acceptance is invented.
    """
    from types import SimpleNamespace

    from pipeline.research.guide_correction_contracts import SourceCoverageReturnScope
    from pipeline.research.guide_correction_cycle import (
        AuthorizedContinuationAuthorityV3,
        parse_authorized_continuation_authority_json,
        qualify_accepted_entry_checkpoint,
    )
    from pipeline.research.guide_owner_inputs import (
        OwnerInputLink,
        OwnerSourceSegment,
        owner_bundle_from_state,
        owner_state,
        parse_owner_input_state,
        verified_current_owner_inputs,
    )

    require_live_archive_access()
    from pipeline.research.guide_correction_contracts import (
        AcceptedComponentCheckpointV1,
        PublicAssessmentReturnScope,
    )
    if isinstance(work_scope, PublicAssessmentReturnScope):
        from pipeline.research.guide_component_checkpoints import load_checkpoint_inputs
        declared = dict(lineage_roots or {})
        checkpoint = AcceptedComponentCheckpointV1.model_validate_json(canonical_bytes(
            verify_artifact_binding(work_scope.accepted_checkpoint, declared).value))
        expected_root = (checkpoint.pending_parent_manifest.root_id if checkpoint.normalization == "retained_parent_after_attempt"
            else checkpoint.owner_state.root_id)
        if expected_root not in checkpoint.artifact_roots or Path(checkpoint.artifact_roots[expected_root]).resolve() != Path(parent_root).resolve():
            raise ParentInputProblem("accepted_checkpoint_parent_path_changed")
        return load_checkpoint_inputs(checkpoint, roots=declared, seed_root=Path(seed_root))
    parent = _Root("parent", Path(parent_root))
    state_path = parent.manifest.get("guide_owner_input_states", {}).get(page_id,
        f"editorial/{page_id}/guide-owner-inputs.json")
    if state_path in parent.files:
        from pipeline.research.guide_correction_contracts import CaptionReturnScope

        if isinstance(work_scope, CaptionReturnScope):
            return _load_explicit_caption_component(parent, state_path, page_id, seed_root=seed_root,
                lineage_roots=lineage_roots, scope=work_scope)
        return load_parent_inputs(parent_root, page_id, seed_root=seed_root, lineage_roots=lineage_roots)
    if not isinstance(work_scope, SourceCoverageReturnScope):
        raise ParentInputProblem("accepted_component_requires_declared_owner_state")
    run_id = parent.manifest["frozen"]["run_id"]
    parent = _Root("owner-" + run_id, Path(parent_root))
    roots = {**dict(lineage_roots or {}), parent.root_id: parent.path}
    runtime, _ = parent.read("runtime-state.json", manifested=False)
    metadata = parent.manifest["frozen"].get("guide_authorized_continuation", {})
    if (runtime.get("state") != "incomplete" or metadata.get("schema_version") != "qualified_authorized_continuation.v3"
            or metadata.get("next_stage") != "selection"):
        raise ParentInputProblem("accepted_component_requires_terminal_v3_selector")
    retained, retained_ref = parent.read("correction/retained-entry-owner.json", manifested=True)
    request_raw, request_ref = parent.read("correction/request.json", manifested=True)
    request = parse_correction_request_json(canonical_bytes(request_raw))
    authority_raw, authority_ref = parent.read("correction/authorized-continuation-authority.json", manifested=True)
    authority = parse_authorized_continuation_authority_json(canonical_bytes(authority_raw))
    if (not isinstance(authority, AuthorizedContinuationAuthorityV3)
            or request.execution.child_run_id != run_id or request.page_id != page_id
            or retained.get("schema_version") != "retained_entry_owner.v1"
            or retained.get("request_sha256") != digest(request.model_dump(mode="json"))
            or authority.new_request_sha256 != digest(request.model_dump(mode="json"))
            or metadata.get("authority_sha256") != digest(authority.model_dump(mode="json"))
            or metadata.get("new_request_sha256") != digest(request.model_dump(mode="json"))
            or parent.manifest["frozen"].get("guide_correction_lineage", {}).get("request_sha256") != digest(request.model_dump(mode="json"))
            or authority.accepted_entry_checkpoint.model_dump(mode="json") != retained.get("accepted_checkpoint")
            or metadata.get("accepted_entry_checkpoint") != retained.get("accepted_checkpoint")
            or retained.get("next_stage") != "selection"):
        raise ParentInputProblem("accepted_component_retained_owner_authority_changed")
    checkpoint_ref = authority.accepted_entry_checkpoint
    old_root = _Root(checkpoint_ref.root_id, roots[checkpoint_ref.root_id])
    state_raw, exact_state = old_root.read(checkpoint_ref.path, manifested=True)
    if exact_state != checkpoint_ref:
        raise ParentInputProblem("accepted_component_retained_checkpoint_changed")
    state = parse_owner_input_state(state_raw)
    if state.frozen_digest != old_root.manifest["frozen_digest"] or state.page_id != page_id:
        raise ParentInputProblem("accepted_component_retained_checkpoint_context_changed")
    old_roots = {**{key: Path(value) for key, value in state.artifact_roots.items()}, **roots}
    prior = load_parent_inputs(old_root.path, page_id, seed_root=Path(seed_root) / "accepted-parent",
        lineage_roots=old_roots, owner_input_bundle=owner_bundle_from_state(state, old_root.manifest_binding))
    checkpoint = qualify_accepted_entry_checkpoint(prior)
    if (checkpoint.state != checkpoint_ref or checkpoint.next_stage != "selection"
            or retained.get("entries_sha256") != digest(owner_state(prior.entries))
            or retained.get("original_owner_check") != checkpoint.owner_check.model_dump(mode="json")
            or work_scope.entries != prior.owner_inputs.provenance.producers.entries):
        raise ParentInputProblem("accepted_component_retained_owner_does_not_reproduce")
    approved_scope = checkpoint.selection_reconciliation.model_dump(mode="json")
    if (metadata.get("selector_question_reconciliation") != approved_scope
            or retained.get("checks") != dict(checkpoint.checks)
            or metadata.get("accepted_entry_source_checks") != dict(checkpoint.checks)):
        raise ParentInputProblem("accepted_component_retained_checks_or_scope_changed")
    prefix = f"editorial/{page_id}/"
    forbidden = ("guide-plan-0.json", "prepared-guide-plan.json", "guide-draft-0.json",
        "prepared-guide-draft-0.json", "guide-public-selection-accepted.json",
        "guide-public-selection-revision-1-accepted.json", "guide-public-selection-producers.json")
    report, _ = parent.read("guide-report.json", manifested=True)
    row = report["pages"][page_id]
    if any(prefix + name in parent.files for name in forbidden) or any(row.get(key) for key in ("page", "prepared_draft", "review")):
        raise ParentInputProblem("accepted_component_cannot_discard_later_accepted_work")
    if (work_scope.selection.root_id != parent.root_id or work_scope.selection_proposal.root_id != parent.root_id
            or parent.read(work_scope.selection.path, manifested=True)[1] != work_scope.selection
            or parent.read(work_scope.selection_proposal.path, manifested=True)[1] != work_scope.selection_proposal):
        raise ParentInputProblem("accepted_component_selector_is_not_exact_current_work")
    phase = _completed_phase(parent, work_scope.selection_proposal.path)
    marker = phase.packet.get("selection_continuation", {})
    context, _ = parent.read(marker["artifact_path"], manifested=True)
    native_request, _ = parent.read("model-operations/" + phase.artifact["header"]["model_operation_id"] + "/codex-request.json")
    if (digest(context) != marker.get("artifact_sha256")
            or context.get("selector_question_reconciliation") != approved_scope
            or phase.artifact["header"]["subject_id"] != page_id
            or phase.packet.get("subject", {}).get("id") != page_id
            or native_request.get("role") != page_id + "-research"):
        raise ParentInputProblem("accepted_component_selector_changed_approved_scope_or_role")
    if phase.artifact.get("source_reads"):
        raise ParentInputProblem("accepted_component_selector_cannot_acquire_source_facts")
    from pipeline.research.guide_delivery import phase_original_records

    if set(phase_original_records(phase)) - prior.owner_inputs.authorized_original_ids:
        raise ParentInputProblem("accepted_component_selector_borrowed_unqualified_originals")
    proposal = SelectionProposal.model_validate(phase.artifact["payload"])
    selection = GuideSelection.model_validate(parent.read(work_scope.selection.path, manifested=True)[0])
    provider = SimpleNamespace(library=prior.library,
        coordinate_observation=lambda key: prior.provider_index.coordinate_observation(key, prior.library),
        quest_start_observation=lambda key: prior.provider_index.quest_start_observation(key, prior.library))
    facade = SimpleNamespace(directory=parent.path, run_id=run_id, manifest=parent.manifest,
        library=prior.library, sources=provider)
    current = verified_current_owner_inputs(facade, prior.basis, prior.entries, selection=selection,
        selection_proposal=proposal, selection_phase_path=phase.path, retained=prior.owner_inputs)
    provenance = prior.owner_inputs.provenance
    native = list(dict.fromkeys([*provenance.native_phases, work_scope.selection_proposal]))
    checkpoint_member = retained_ref.model_copy(update={"json_member": "accepted_checkpoint",
        "canonical_payload_sha256": digest(retained["accepted_checkpoint"])})
    links = [*provenance.lineage_links, OwnerInputLink(source=checkpoint_member, target=checkpoint_ref, kind="artifact_binding")]
    normalized = provenance.model_copy(deep=True, update={
        "parent_manifest": parent.manifest_binding, "selection_proposal": proposal, "selection": selection,
        "producers": provenance.producers.model_copy(update={"selection_proposal": work_scope.selection_proposal,
            "selection": work_scope.selection}), "native_phases": native,
        "immutable_inputs": list(dict.fromkeys([*provenance.immutable_inputs, retained_ref, request_ref, authority_ref])),
        "lineage_links": links,
        "source_segments": [*provenance.source_segments, OwnerSourceSegment(root_id=parent.root_id,
            operations=[], start_view=prior.source_bindings.capture_view_sha256, final_view=prior.source_bindings.capture_view_sha256)]})
    # The explicit ephemeral bundle is HOST provenance, never a forged saved state.
    result = load_parent_inputs(parent.path, page_id, seed_root=Path(seed_root) / "current",
        lineage_roots=current.artifact_roots, owner_input_bundle=normalized)
    if (owner_state(result.entries) != owner_state(prior.entries) or result.selection != current.selection
            or result.selection_proposal != current.selection_proposal
            or any(getattr(result.source_bindings, key) != getattr(prior.source_bindings, key)
                for key in ("capture_view_sha256", "reader_view_sha256", "registry_sha256"))):
        raise ParentInputProblem("accepted_component_normalization_changed_accepted_facts")
    receipt = {"schema_version": "accepted_component_input_normalization.v1",
        "kind": "retained_owner_current_selector", "parent_manifest": parent.manifest_binding.model_dump(mode="json"),
        "request": request_ref.model_dump(mode="json"), "execution_authority": authority_ref.model_dump(mode="json"),
        "retained_owner": retained_ref.model_dump(mode="json"), "accepted_checkpoint": checkpoint_ref.model_dump(mode="json"),
        "current_selector": work_scope.selection_proposal.model_dump(mode="json"),
        "current_selection": work_scope.selection.model_dump(mode="json"), "normalized_bundle_sha256": digest(normalized.model_dump(mode="json")),
        "current_owner_snapshot_sha256": result.owner_inputs.snapshot_sha256,
        "selection_inventory_complete": selection.inventory_complete,
        "native_choices_requalified": True, "whole_owner_acceptance_claimed": False,
        "native_file_changed": False, "parent_file_changed": False}
    return replace(result, accepted_component_normalization=receipt)


def _load_explicit_caption_component(parent: _Root, state_path: str, page_id: str, *,
        seed_root: Path, lineage_roots: Mapping[str, Path] | None, scope: Any) -> LoadedCorrectionInputs:
    """Qualify the explicitly selected real composition without rewriting an older selection."""
    from pipeline.research.guide_authoring_artifacts import (
        GuideAuthoringArtifactsV2,
        SavedGuideOutputV1,
        read_model,
    )
    from pipeline.research.guide_owner_inputs import (
        owner_bundle_from_state,
        owner_state,
        parse_owner_input_state,
    )

    raw_state, state_ref = parent.read(state_path, manifested=True)
    state = parse_owner_input_state(raw_state)
    if (state.frozen_digest != parent.manifest["frozen_digest"] or state.page_id != page_id
            or getattr(state, "authoring_output", None) is None):
        raise ParentInputProblem("accepted_caption_parent_state_changed")
    parent = _Root(state.producer_root_id, parent.path)
    state_ref = parent.read(state_path, manifested=True)[1]
    roots = {**{key: Path(value) for key, value in state.artifact_roots.items()}, **dict(lineage_roots or {})}
    roots[state.producer_root_id] = parent.path
    if (scope.authoring.root_id not in roots
            or Path(roots[scope.authoring.root_id]).resolve() != parent.path.resolve()
            or parent.manifest["artifacts"].get(scope.authoring.path) != scope.authoring.raw_sha256):
        raise ParentInputProblem("accepted_caption_explicit_authoring_not_manifested")
    record = read_model(scope.authoring, roots, GuideAuthoringArtifactsV2)
    if (record.page_id != page_id or record.depiction_key != state.depiction_key
            or verify_artifact_binding(record.selection, roots).value != verify_artifact_binding(scope.selection, roots).value
            or record.prepared_plan != scope.prepared_plan
            or record.producer.prepared_body != scope.prepared_body
            or record.producer.prepared_caption != scope.prepared_caption
            or record.producer.caption_assignment != scope.caption_assignment
            or scope.entries != state.producers.entries or scope.selection != state.producers.selection
            or scope.selection_proposal != state.producers.selection_proposal):
        raise ParentInputProblem("accepted_caption_explicit_component_scope_changed")
    output = read_model(record.saved_output, roots, SavedGuideOutputV1)
    # Normal preview reports are comparison/history, not manifested native authority.
    report, report_ref = parent.read("guide-report.json", manifested="guide-report.json" in parent.files)
    old_row = report["pages"][page_id]
    declared = old_row.get("selected_output", {}).get("authoring")
    current_declared = _require_current_caption_pair(parent, page_id, scope.authoring, record.saved_output, roots)
    if (state.authoring_output == scope.authoring
            and (declared is None or declared == scope.authoring.model_dump(mode="json"))
            and all(old_row.get(key) == value for key, value in output.row().items())):
        return load_parent_inputs(parent.path, page_id, seed_root=seed_root, lineage_roots=lineage_roots)
    if not current_declared:
        raise ParentInputProblem("accepted_caption_current_output_not_declared")
    bundle = owner_bundle_from_state(state, parent.manifest_binding)
    refs = list(bundle.native_phases)
    for ref in (record.producer.caption_phase, record.producer.body_phase, record.plan_proposal):
        root = _Root(ref.root_id, roots[ref.root_id])
        value, whole = root.read(ref.path, manifested=True)
        if "header" not in value or value["header"].get("subject_id") != page_id:
            raise ParentInputProblem("accepted_caption_component_native_producer_missing")
        if whole not in refs:
            refs.append(whole)
    selected = bundle.model_copy(update={"authoring_output": scope.authoring, "reviewed_output": None,
        "native_phases": refs, "rank_dependencies": None}, deep=True)
    loaded = load_parent_inputs(parent.path, page_id, seed_root=seed_root, lineage_roots=roots,
        owner_input_bundle=selected, _accepted_authoring=scope.authoring)
    if (owner_state(loaded.entries) != owner_state(state.entries) or loaded.selection != state.selection
            or loaded.selection_proposal != state.selection_proposal or loaded.raw_review is not None
            or loaded.authoring_reference != scope.authoring):
        raise ParentInputProblem("accepted_caption_normalization_changed_other_owners")
    receipt = {"schema_version": "accepted_component_authoring_normalization.v1",
        "parent_manifest": parent.manifest_binding.model_dump(mode="json"),
        "prior_owner_state": state_ref.model_dump(mode="json"),
        "prior_report": report_ref.model_dump(mode="json"),
        "prior_report_page_sha256": old_row.get("page_sha256"),
        "prior_authoring": state.authoring_output.model_dump(mode="json"),
        "prior_review": state.reviewed_output.model_dump(mode="json") if state.reviewed_output else None,
        "current_authoring": scope.authoring.model_dump(mode="json"),
        "current_body": scope.prepared_body.model_dump(mode="json"),
        "current_page": loaded.protected_authoring.recipe.page.model_dump(mode="json"),
        "source_and_selector_producers": state.producers.model_dump(mode="json"),
        "classification": "host_selected_native_components_not_new_source_or_review_approval"}
    return replace(loaded, accepted_component_normalization=receipt)


def _require_current_caption_pair(parent: _Root, page_id: str, authoring: GuideArtifactBinding,
        saved: GuideArtifactBinding, roots: Mapping[str, Path]) -> bool:
    """Use the declared output order, never the selected older fallback or a timestamp."""
    from pipeline.research.guide_authoring_artifacts import (
        GuidePageProgressV1,
        SavedGuideOutputV1,
        read_model,
    )

    path = parent.manifest.get("guide_page_progress", {}).get(page_id)
    if path is None:
        return False
    progress = GuidePageProgressV1.model_validate_json(canonical_bytes(parent.read(path, manifested=True)[0]))
    if (progress.page_id != page_id or not progress.saved_outputs
            or progress.saved_outputs[-1].authoring != authoring
            or progress.saved_outputs[-1].saved != saved):
        raise ParentInputProblem("accepted_caption_requires_latest_declared_output")
    output = read_model(saved, roots, SavedGuideOutputV1)
    if output.page_id != page_id:
        raise ParentInputProblem("accepted_caption_saved_output_page_changed")
    return True
