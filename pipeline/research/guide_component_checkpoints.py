"""Accepted source/selection inputs remain usable after a later public rejection.

These records are host provenance, not source judgments or public approval.  The
ordinary owner factories still authenticate every accepted component and native
proposal/check.  A recovered record is appended now; old runs are never edited.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from pipeline.research.guide_correction_contracts import (
    SHA256,
    AcceptedComponentCheckpointV1,
    ComponentWorkAuthorization,
    ComponentWorkReview,
    CorrectionModel,
    GuideArtifactBinding,
    GuideCorrectionRequestV8,
    PublicAssessmentOnlyPermission,
    PublicAssessmentReturnScope,
    PublicSelectionReturnScope,
    component_work_identity,
    parse_correction_request_json,
    verify_artifact_binding,
)
from pipeline.research.guide_public_selection_io import PublicSelectionProducerReceipt
from pipeline.research.runtime import canonical_bytes, digest


class PublicAssessmentReturnReceipt(CorrectionModel):
    schema_version: Literal["public_assessment_return_receipt.v1"] = "public_assessment_return_receipt.v1"
    authority: GuideArtifactBinding
    scope_sha256: SHA256
    assessment_permission: GuideArtifactBinding
    accepted_checkpoint: GuideArtifactBinding
    producers: PublicSelectionProducerReceipt


_ASSESSMENT_CAPABILITY = object()


@dataclass(frozen=True)
class QualifiedPublicAssessmentReturn:
    public: Any
    receipt: PublicAssessmentReturnReceipt
    _capability: object
    _sha256: str

    def validate(self) -> None:
        self.public.validate()
        if (self._capability is not _ASSESSMENT_CAPABILITY
                or self._sha256 != digest(self.receipt.model_dump(mode="json"))):
            raise ValueError("Public assessment return changed its qualified native proof")


def assessment_scope_core(scope: PublicAssessmentReturnScope) -> str:
    return digest(scope.model_dump(mode="json", exclude={"assessment_permission"}))


def _merge_roots(*groups: Mapping[str, Path | str]) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for group in groups:
        for key, value in group.items():
            path = Path(value).resolve()
            if key in result and result[key] != path:
                raise ValueError("Accepted checkpoint has conflicting declared roots: " + key)
            result[key] = path
    return result


def _accepted_inputs(checkpoint: AcceptedComponentCheckpointV1, *, roots: Mapping[str, Path],
                     seed_root: Path) -> Any:
    from pipeline.research.guide_correction_inputs import _Root, load_parent_inputs
    from pipeline.research.guide_owner_inputs import (
        owner_bundle_from_state,
        parse_owner_input_state,
    )

    declared = _merge_roots(checkpoint.artifact_roots, roots)
    verify_artifact_binding(checkpoint.accepted_parent_manifest, declared)
    state = parse_owner_input_state(verify_artifact_binding(checkpoint.owner_state, declared).value)
    accepted = _Root(checkpoint.owner_state.root_id, declared[checkpoint.owner_state.root_id])
    if ((checkpoint.normalization == "retained_parent_after_attempt"
             and accepted.manifest_binding != checkpoint.accepted_parent_manifest)
            or accepted.manifest["artifacts"].get(checkpoint.owner_state.path) != checkpoint.owner_state.raw_sha256
            or state.frozen_digest != accepted.manifest["frozen_digest"]
            or checkpoint.producer_frozen_digest is not None and state.frozen_digest != checkpoint.producer_frozen_digest
            or (state.page_id, state.depiction_key) != (checkpoint.page_id, checkpoint.depiction_key)):
        raise ValueError("Accepted checkpoint changed its actual manifested owner state")
    loaded = load_parent_inputs(accepted.path, checkpoint.page_id, seed_root=seed_root,
        lineage_roots=declared, owner_input_bundle=owner_bundle_from_state(state, accepted.manifest_binding),
        _seed_root_id="checkpoint-seed-" + digest(str(seed_root.resolve()))[:16])
    if (_owner_content_identity(loaded.owner_inputs) != checkpoint.accepted_content_sha256
            or _owner_source_identity(loaded.owner_inputs) != checkpoint.source_authority_sha256):
        raise ValueError("Accepted checkpoint does not reproduce its verified inputs")
    return loaded


def _pending_attempt(checkpoint: AcceptedComponentCheckpointV1, *, roots: Mapping[str, Path]) -> Any:
    from pipeline.research.guide_correction_inputs import _Root

    declared = _merge_roots(checkpoint.artifact_roots, roots)
    if checkpoint.normalization == "accepted_state":
        current = _Root(checkpoint.owner_state.root_id, declared[checkpoint.owner_state.root_id])
        state, actual = current.read(checkpoint.owner_state.path, manifested=True)
        if (current.manifest["frozen_digest"] != checkpoint.producer_frozen_digest
                or actual != checkpoint.owner_state
                or state.get("frozen_digest") != checkpoint.producer_frozen_digest
                or state.get("page_id") != checkpoint.page_id
                or checkpoint.request_identity_sha256 != digest(current.manifest["frozen"].get("guide_correction_lineage", {}))):
            raise ValueError("Accepted checkpoint changed its producing frozen identity")
        return current
    pending = _Root(checkpoint.pending_parent_manifest.root_id,
                    declared[checkpoint.pending_parent_manifest.root_id])
    if pending.manifest_binding != checkpoint.pending_parent_manifest:
        raise ValueError("Accepted checkpoint changed its pending attempt")
    request = parse_correction_request_json(canonical_bytes(
        verify_artifact_binding(checkpoint.pending_request, declared).value))
    if not isinstance(request, GuideCorrectionRequestV8) or not isinstance(request.work_scope, PublicSelectionReturnScope):
        raise ValueError("Recovered checkpoint requires a real V8 public-return predecessor")
    authority = ComponentWorkAuthorization.model_validate_json(canonical_bytes(
        verify_artifact_binding(checkpoint.pending_authorization, declared).value))
    review = ComponentWorkReview.model_validate_json(canonical_bytes(
        verify_artifact_binding(checkpoint.pending_review, declared).value))
    claim = verify_artifact_binding(checkpoint.pending_claim, declared).value
    attempt_roots = dict(declared)
    if set(checkpoint.attempt_input_roots) - {"correction-seed"}:
        raise ValueError("Recovery cannot remap historical producer namespaces")
    # The importer-local projection is not a native/source producer.  Reproduce
    # every old binding exactly before assigning that name in the attempt view.
    state = verify_artifact_binding(checkpoint.owner_state, declared).value
    if checkpoint.attempt_input_roots and _contains_binding_root(state, "correction-seed"):
        raise ValueError("Recovery cannot replace an accepted producer namespace")
    attempt_roots.update({key: Path(value) for key, value in checkpoint.attempt_input_roots.items()})
    for role in request.inputs:
        for reference in role.artifacts:
            verify_artifact_binding(reference, attempt_roots)
    if (verify_artifact_binding(request.work_authorization, attempt_roots).value != authority.model_dump(mode="json")
            or verify_artifact_binding(request.work_review, attempt_roots).value != review.model_dump(mode="json")):
        raise ValueError("Recovered original authority bytes differ from their manifested copies")
    frozen = pending.manifest["frozen"]
    metadata = frozen.get("guide_component_work", {})
    lineage = frozen.get("guide_correction_lineage", {})
    if (not isinstance(request, GuideCorrectionRequestV8)
            or not isinstance(request.work_scope, PublicSelectionReturnScope)
            or request.page_id != checkpoint.page_id
            or pending.read("correction/request.json", manifested=True)[1] != checkpoint.pending_request
            or pending.read("correction/component-work-authority.json", manifested=True)[1] != checkpoint.pending_authorization
            or pending.read("correction/component-work-review.json", manifested=True)[1] != checkpoint.pending_review
            or request.parent_manifest.raw_sha256 != checkpoint.accepted_parent_manifest.raw_sha256
            or metadata.get("request_sha256") != digest(request.model_dump(mode="json"))
            or metadata.get("work_identity_sha256") != component_work_identity(request)
            or metadata.get("scope_sha256") != digest(request.work_scope.model_dump(mode="json"))
            or metadata.get("authority_raw_sha256") != request.work_authorization.raw_sha256
            or metadata.get("review_raw_sha256") != request.work_review.raw_sha256
            or authority.work_identity_sha256 != component_work_identity(request)
            or authority.work_scope_sha256 != digest(request.work_scope.model_dump(mode="json"))
            or authority.parent_manifest != request.parent_manifest
            or authority.page_id != checkpoint.page_id
            or review.work_identity_sha256 != component_work_identity(request)
            or review.work_scope_sha256 != authority.work_scope_sha256
            or review.execution_sha256 != authority.execution_sha256
            or authority.execution_sha256 != digest(request.execution.model_dump(mode="json"))
            or review.authorization_raw_sha256 != request.work_authorization.raw_sha256
            or review.verdict != "GO"
            or review.implementer_id != authority.implementer_id
            or review.reviewer_id == authority.implementer_id
            or lineage.get("claim_sha256") != checkpoint.pending_claim_sha256
            or digest(claim) != checkpoint.pending_claim_sha256
            or claim.get("binding", {}).get("request_sha256") != digest(request.model_dump(mode="json"))
            or claim.get("binding", {}).get("child_run_id") != frozen.get("run_id")
            or claim.get("component_work") != metadata):
        raise ValueError("Recovered checkpoint lacks its exact settled attempt and original permission")
    return pending


def reconstruct_accepted_component_checkpoint(parent_root: Path, page_id: str, *,
        accepted_parent_root: Path, attempt_claim: GuideArtifactBinding,
        seed_root: Path, lineage_roots: Mapping[str, Path]) -> tuple[AcceptedComponentCheckpointV1, Any]:
    """Append a truthful normalization of accepted inputs to an actual V8 attempt."""
    from pipeline.research.guide_correction_inputs import _Root, load_parent_inputs
    from pipeline.research.guide_public_selection_io import public_selection_context_from_owner

    pending = _Root("pending-" + Path(parent_root).name, parent_root)
    old = parse_correction_request_json(canonical_bytes(pending.read("correction/request.json", manifested=True)[0]))
    if not isinstance(old, GuideCorrectionRequestV8) or not isinstance(old.work_scope, PublicSelectionReturnScope):
        raise ValueError("Checkpoint normalization requires an actual rejected public component attempt")
    prior = load_parent_inputs(accepted_parent_root, page_id, seed_root=seed_root / "accepted",
                              lineage_roots=lineage_roots,
                              _seed_root_id="checkpoint-seed-" + digest(str((seed_root / "accepted").resolve()))[:16])
    if prior.parent_manifest.raw_sha256 != old.parent_manifest.raw_sha256:
        raise ValueError("Normalization changed the exact accepted predecessor")
    accepted = _Root(prior.parent_manifest.root_id, accepted_parent_root)
    path = accepted.manifest.get("guide_owner_input_states", {}).get(page_id)
    if path is None:
        raise ValueError("Normalization predecessor has no authenticated accepted owner state")
    roots = _merge_roots(prior.artifact_roots, lineage_roots, {pending.root_id: pending.path,
                        accepted.root_id: accepted.path})
    context = public_selection_context_from_owner(prior.owner_inputs, selection=prior.selection)
    attempt_inputs = {}
    old_seed_refs = [reference for role in old.inputs for reference in role.artifacts
                     if reference.root_id == "correction-seed"]
    if old_seed_refs:
        local_projection = prior.source_seed_path.parent
        for reference in old_seed_refs:
            verify_artifact_binding(reference, {"correction-seed": local_projection})
        attempt_inputs["correction-seed"] = str(local_projection)
    checkpoint = AcceptedComponentCheckpointV1(page_id=page_id, depiction_key=prior.depiction_key,
        owner_state=accepted.read(path, manifested=True)[1], accepted_parent_manifest=accepted.manifest_binding,
        pending_parent_manifest=pending.manifest_binding, accepted_content_sha256=_owner_content_identity(prior.owner_inputs),
        source_authority_sha256=_owner_source_identity(prior.owner_inputs),
        assignment_identity_sha256=old.work_scope.assignment_identity_sha256,
        current_context_sha256=digest(context), artifact_roots={k: str(v) for k, v in _checkpoint_roots(
            accepted.read(path, manifested=True)[0], roots).items()},
        attempt_input_roots=attempt_inputs,
        pending_request=pending.read("correction/request.json", manifested=True)[1],
        pending_authorization=pending.read("correction/component-work-authority.json", manifested=True)[1],
        pending_review=pending.read("correction/component-work-review.json", manifested=True)[1],
        pending_claim=attempt_claim, pending_claim_sha256=pending.manifest["frozen"]["guide_correction_lineage"]["claim_sha256"],
        normalization="retained_parent_after_attempt")
    loaded = load_checkpoint_inputs(checkpoint, roots=roots, seed_root=seed_root / "normalized", _accepted=prior)
    return checkpoint, loaded


def load_checkpoint_inputs(checkpoint: AcceptedComponentCheckpointV1, *,
        roots: Mapping[str, Path], seed_root: Path, _accepted: Any = None) -> Any:
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_owner_inputs import OwnerSourceSegment, owner_state
    from pipeline.research.guide_public_selection_io import public_selection_context_from_owner

    if _accepted is not None:
        from pipeline.research.guide_correction_inputs import LoadedCorrectionInputs
        from pipeline.research.guide_owner_inputs import VerifiedGuideOwnerInputs
        if not isinstance(_accepted, LoadedCorrectionInputs) or not isinstance(_accepted.owner_inputs, VerifiedGuideOwnerInputs):
            raise ValueError("Checkpoint reuse requires genuine verified owner inputs")
        _accepted.owner_inputs.validate()
        if (_accepted.parent_manifest != checkpoint.accepted_parent_manifest
                or _owner_content_identity(_accepted.owner_inputs) != checkpoint.accepted_content_sha256
                or _owner_source_identity(_accepted.owner_inputs) != checkpoint.source_authority_sha256):
            raise ValueError("Reused verified checkpoint inputs do not match this exact reconstruction")
        accepted = _accepted
    else:
        accepted = _accepted_inputs(checkpoint, roots=roots, seed_root=seed_root / "accepted")
    pending = _pending_attempt(checkpoint, roots=roots)
    if checkpoint.normalization == "accepted_state":
        return accepted
    declared = _merge_roots(checkpoint.artifact_roots, roots, accepted.artifact_roots,
                            {pending.root_id: pending.path})
    old = parse_correction_request_json(canonical_bytes(pending.read("correction/request.json", manifested=True)[0]))
    owner = accepted.owner_inputs
    if any(getattr(old.work_scope, name) != getattr(owner.provenance.producers, name)
           for name in ("entries", "selection_proposal", "selection")):
        raise ValueError("Normalized attempt changed accepted components")
    context = public_selection_context_from_owner(owner, selection=accepted.selection)
    if digest(context) != checkpoint.current_context_sha256:
        raise ValueError("Normalized checkpoint changed current selected-card conditions")
    provenance = owner.provenance
    # This is a new host declaration, never an invented historical state file.
    bundle = provenance.model_copy(deep=True, update={"parent_manifest": pending.manifest_binding,
        "immutable_inputs": list(dict.fromkeys([*provenance.immutable_inputs,
            checkpoint.owner_state, checkpoint.pending_request, checkpoint.pending_authorization,
            checkpoint.pending_review, checkpoint.pending_claim])),
        "source_segments": [*provenance.source_segments, OwnerSourceSegment(root_id=pending.root_id,
            operations=[], start_view=accepted.source_bindings.capture_view_sha256,
            final_view=accepted.source_bindings.capture_view_sha256)]})
    loaded = load_parent_inputs(pending.path, checkpoint.page_id, seed_root=seed_root / "current",
        lineage_roots=declared, owner_input_bundle=bundle,
        _seed_root_id="checkpoint-seed-" + digest(str((seed_root / "current").resolve()))[:16])
    if (owner_state(loaded.entries) != owner_state(accepted.entries)
            or loaded.selection != accepted.selection or loaded.selection_proposal != accepted.selection_proposal
            or loaded.source_bindings != accepted.source_bindings):
        raise ValueError("Normalization changed accepted facts or selection")
    prior, assignment, _ = _assessment_checkpoint(loaded)
    if _assignment_identity(assignment) != checkpoint.assignment_identity_sha256:
        raise ValueError("Normalization changed the exact attempted assignment")
    normalization = {"schema_version": "accepted_component_input_normalization.v2",
        "classification": "Host reconstruction now; no historical checkpoint or public acceptance is asserted",
        "checkpoint": checkpoint.model_dump(mode="json"),
        "prior_proposal": prior.prior_proposal.model_dump(mode="json"),
        "prior_assessment": prior.prior_assessment.model_dump(mode="json"),
        "normalized_bundle_sha256": digest(bundle.model_dump(mode="json"))}
    return replace(loaded, accepted_component_normalization=normalization)


def _assessment_checkpoint(inputs: Any) -> Any:
    from pipeline.research.guide_correction_inputs import prewriting_public_reassessment_checkpoint
    return prewriting_public_reassessment_checkpoint(inputs)


def validate_public_assessment_scope(inputs: Any, scope: PublicAssessmentReturnScope, *,
        roots: Mapping[str, Path], require_parent: bool = True) -> tuple[Any, Any, Any, PublicAssessmentOnlyPermission]:
    """Authenticate an unchanged, safe, supported proposal and one-check grant."""
    from types import SimpleNamespace

    checkpoint = AcceptedComponentCheckpointV1.model_validate_json(canonical_bytes(
        verify_artifact_binding(scope.accepted_checkpoint, roots).value))
    pending = _pending_attempt(checkpoint, roots=roots)
    view = SimpleNamespace(owner_inputs=inputs.owner_inputs, page_id=inputs.page_id,
        library=inputs.library, parent_root=pending.path, parent_manifest=pending.manifest_binding,
        artifact_roots=roots, raw_draft=None, bound_prose=None, prepared_draft=None,
        protected_authoring=None, plan_proposal=None, prepared_plan=None)
    prior, assignment, proposer = _assessment_checkpoint(view)
    if (scope.prior_proposal, scope.prior_assessment) != (prior.prior_proposal, prior.prior_assessment):
        raise ValueError("Assessment return must select the exact latest genuine pair")
    owner = inputs.owner_inputs
    if any(getattr(scope, name) != getattr(owner.provenance.producers, name)
           for name in ("entries", "selection_proposal", "selection")):
        raise ValueError("Assessment return changed accepted owner components")
    if (_assignment_identity(assignment) != scope.assignment_identity_sha256
            or verify_artifact_binding(scope.assignment, roots).value != assignment.model_dump(mode="json")):
        raise ValueError("Assessment return changed its exact original assignment")
    if (checkpoint.page_id != inputs.page_id or checkpoint.depiction_key != inputs.depiction_key
            or require_parent and pending.manifest_binding.raw_sha256 != inputs.parent_manifest.raw_sha256
            or checkpoint.assignment_identity_sha256 != scope.assignment_identity_sha256
            or checkpoint.current_context_sha256 != prior.current_context_sha256):
        raise ValueError("Assessment scope differs from its accepted-input checkpoint")
    _pending_attempt(checkpoint, roots=roots)
    permission = PublicAssessmentOnlyPermission.model_validate_json(canonical_bytes(
        verify_artifact_binding(scope.assessment_permission, roots).value))
    if permission.page_id != inputs.page_id or permission.scope_core_sha256 != assessment_scope_core(scope):
        raise ValueError("Assessment-only return lacks its exact one-check permission")
    return prior, assignment, proposer, permission


def _assessment_authority(inputs: Any, scope: PublicAssessmentReturnScope, *,
        authority: GuideArtifactBinding, roots: Mapping[str, Path], permission: PublicAssessmentOnlyPermission) -> Any:
    from pipeline.research.guide_correction_inputs import _Root

    root = _Root(authority.root_id, roots[authority.root_id])
    request = parse_correction_request_json(canonical_bytes(
        verify_artifact_binding(authority, roots).value))
    auth_raw, auth_ref = root.read("correction/component-work-authority.json", manifested=True)
    review_raw, review_ref = root.read("correction/component-work-review.json", manifested=True)
    auth = ComponentWorkAuthorization.model_validate_json(canonical_bytes(auth_raw))
    review = ComponentWorkReview.model_validate_json(canonical_bytes(review_raw))
    metadata = root.manifest["frozen"].get("guide_component_work", {})
    if (authority.path != "correction/request.json"
            or root.read(authority.path, manifested=True)[1] != authority
            or not isinstance(request, GuideCorrectionRequestV8) or request.work_scope != scope
            or metadata.get("request_sha256") != digest(request.model_dump(mode="json"))
            or metadata.get("scope_sha256") != digest(scope.model_dump(mode="json"))
            or metadata.get("work_identity_sha256") != component_work_identity(request)
            or metadata.get("authority_raw_sha256") != auth_ref.raw_sha256
            or metadata.get("review_raw_sha256") != review_ref.raw_sha256
            or auth_ref.raw_sha256 != request.work_authorization.raw_sha256
            or review_ref.raw_sha256 != request.work_review.raw_sha256
            or auth.max_public_pairs != 0 or auth.transition is not None
            or metadata.get("assessment_turns") != 1
            or metadata.get("assessment_permission") != scope.assessment_permission.model_dump(mode="json")
            or metadata.get("accepted_checkpoint") != scope.accepted_checkpoint.model_dump(mode="json")
            or (auth.authorizer_id, review.reviewer_id, auth.implementer_id)
                != (permission.authorizer_id, permission.reviewer_id, permission.implementer_id)):
        raise ValueError("Assessment return lacks its exact admitted one-check authority")
    return root


def qualify_public_assessment_return(inputs: Any, scope: PublicAssessmentReturnScope, *,
        receipt: Any, roots: Mapping[str, Path], library: Any,
        authority_binding: GuideArtifactBinding) -> QualifiedPublicAssessmentReturn:
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_public_selection_io import (
        _public_return_basis,
        _public_selection_review_phases,
        qualify_public_selection,
    )

    if library is not inputs.library:
        raise ValueError("Assessment return changed the accepted source library")
    _, assignment, _, permission = validate_public_assessment_scope(inputs, scope, roots=roots, require_parent=False)
    saved = PublicAssessmentReturnReceipt.model_validate_json(canonical_bytes(receipt))
    transaction = _assessment_authority(inputs, scope, authority=authority_binding, roots=roots, permission=permission)
    if (saved.authority != authority_binding or saved.scope_sha256 != digest(scope.model_dump(mode="json"))
            or saved.assessment_permission != scope.assessment_permission or saved.accepted_checkpoint != scope.accepted_checkpoint
            or saved.producers.proposal != scope.prior_proposal):
        raise ValueError("Assessment return receipt changed its unchanged proposal or permission")
    from pipeline.research.guide_public_selection_io import public_selection_context_from_owner

    phases = _public_selection_review_phases(saved.producers.proposal, saved.producers.assessment,
        assignment=assignment, library=library, roots=roots,
        native_origins=inputs.owner_inputs.provenance.native_origins,
        current_selection_context=public_selection_context_from_owner(inputs.owner_inputs, selection=inputs.selection))
    check_root = _Root(saved.producers.assessment.root_id, roots[saved.producers.assessment.root_id])
    check = phases[1]
    native_request = check_root.read("model-operations/" + check.artifact["header"]["model_operation_id"] + "/codex-request.json")[0]
    if (check_root.path != transaction.path or native_request.get("role") != inputs.page_id + "-boundary"
            or not saved.producers.assessment.path.endswith("/guide-public-selection-reassessment-check.json")):
        raise ValueError("Assessment return did not use its one current independent boundary check")
    public = qualify_public_selection(saved.producers, owner=inputs.owner_inputs, basis=_public_return_basis(inputs),
        selection=inputs.selection, library=library, roots=roots,
        native_origins=inputs.owner_inputs.provenance.native_origins)
    return QualifiedPublicAssessmentReturn(public, saved, _ASSESSMENT_CAPABILITY,
        digest(saved.model_dump(mode="json")))


def run_public_assessment_return(run: Any, inputs: Any, scope: PublicAssessmentReturnScope, *,
        authority_binding: GuideArtifactBinding, artifact_roots: Mapping[str, Path]) -> QualifiedPublicAssessmentReturn:
    from pipeline.research.guide_owner_inputs import _current_root
    from pipeline.research.guide_public_selection import reassess_public_selection
    from pipeline.research.guide_public_selection_io import (
        public_selection_context_from_owner,
        public_selection_producer_receipt,
    )

    current = _current_root(run)
    roots = _merge_roots(artifact_roots, {current.root_id: current.path})
    _, assignment, proposer, permission = validate_public_assessment_scope(inputs, scope, roots=roots)
    _assessment_authority(inputs, scope, authority=authority_binding, roots=roots, permission=permission)
    run.save(f"editorial/{inputs.page_id}/guide-public-selection-assignment.json", assignment.model_dump(mode="json"))
    selected, prefix = reassess_public_selection(run, assignment=assignment, proposer=proposer,
        current_selection_context=public_selection_context_from_owner(inputs.owner_inputs, selection=inputs.selection))
    producers = public_selection_producer_receipt(run, assignment=assignment, selection_result=selected,
        phase_prefix=prefix, proposal_binding=scope.prior_proposal)
    receipt = PublicAssessmentReturnReceipt(authority=authority_binding,
        scope_sha256=digest(scope.model_dump(mode="json")), assessment_permission=scope.assessment_permission,
        accepted_checkpoint=scope.accepted_checkpoint, producers=producers)
    run.save("correction/public-assessment-return.json", receipt.model_dump(mode="json"))
    qualified = qualify_public_assessment_return(inputs, scope, receipt=receipt.model_dump(mode="json"),
        roots=roots, library=inputs.library, authority_binding=authority_binding)
    run.save(f"editorial/{inputs.page_id}/guide-public-selection-producers.json", producers.model_dump(mode="json"))
    return qualified


def qualify_public_assessment_commit(owner: Any, binding: GuideArtifactBinding, *,
        roots: Mapping[str, Path], library: Any) -> QualifiedPublicAssessmentReturn:
    from types import SimpleNamespace

    from pipeline.research.guide_correction_inputs import _Root

    saved = PublicAssessmentReturnReceipt.model_validate_json(canonical_bytes(verify_artifact_binding(binding, roots).value))
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(saved.authority, roots).value))
    root = _Root(binding.root_id, roots[binding.root_id])
    authority_root = _Root(saved.authority.root_id, roots[saved.authority.root_id])
    if (binding.path != "correction/public-assessment-return.json" or root.path != authority_root.path
            or not isinstance(request, GuideCorrectionRequestV8) or not isinstance(request.work_scope, PublicAssessmentReturnScope)):
        raise ValueError("Public assessment commit belongs to another transaction")
    inputs = SimpleNamespace(owner_inputs=owner, page_id=owner.selection.page_id, depiction_key=owner.basis.depiction_key
        if hasattr(owner.basis, "depiction_key") else request.page_id, library=library, selection=owner.selection)
    checkpoint = AcceptedComponentCheckpointV1.model_validate_json(canonical_bytes(
        verify_artifact_binding(request.work_scope.accepted_checkpoint, roots).value))
    inputs.depiction_key = checkpoint.depiction_key
    return qualify_public_assessment_return(inputs, request.work_scope, receipt=saved.model_dump(mode="json"),
        roots=roots, library=library, authority_binding=saved.authority)


def _assignment_identity(assignment: Any) -> str:
    from pipeline.research.guide_public_selection_io import public_return_assignment_identity
    return public_return_assignment_identity(assignment)


def persist_accepted_component_checkpoint(run: Any, owner: Any, *, depiction_key: str,
        assignment: Any) -> GuideArtifactBinding:
    """Persist the approved frontier before dispatch, without terminal-hash cycles."""
    from pipeline.research.guide_owner_inputs import (
        _current_root,
        owner_producer_binding,
        persist_current_owner_inputs,
    )
    from pipeline.research.guide_public_selection_io import public_selection_context_from_owner

    state_path = persist_current_owner_inputs(run, owner, depiction_key=depiction_key)
    provenance = owner.provenance
    if provenance is None:
        raise ValueError("Accepted checkpoint requires authenticated original source provenance")
    current = _current_root(run)
    roots = _merge_roots(owner.artifact_roots, {current.root_id: current.path})
    checkpoint = AcceptedComponentCheckpointV1(page_id=owner.selection.page_id, depiction_key=depiction_key,
        owner_state=owner_producer_binding(run, state_path),
        accepted_parent_manifest=provenance.parent_manifest,
        pending_parent_manifest=provenance.parent_manifest,
        accepted_content_sha256=_owner_content_identity(owner),
        source_authority_sha256=_owner_source_identity(owner),
        assignment_identity_sha256=_assignment_identity(assignment),
        current_context_sha256=digest(public_selection_context_from_owner(owner, selection=owner.selection)),
        artifact_roots={key: str(path) for key, path in _checkpoint_roots(
            current.read(state_path, manifested=True)[0], roots).items()},
        producer_frozen_digest=run.manifest["frozen_digest"],
        request_identity_sha256=digest(run.manifest["frozen"].get("guide_correction_lineage", {})))
    path = "correction/accepted-input-checkpoints/" + digest(checkpoint.model_dump(mode="json")) + ".json"
    run.save(path, checkpoint.model_dump(mode="json"))
    run.manifest.setdefault("accepted_component_checkpoints", {})[owner.selection.page_id] = path
    run.save(path, checkpoint.model_dump(mode="json"))
    return owner_producer_binding(run, path)


def _owner_content_identity(owner: Any) -> str:
    from pipeline.research.guide_owner_inputs import owner_state
    return digest({"basis": owner_state(owner.basis), "entries": owner_state(owner.entries),
        "selection": owner.selection.model_dump(mode="json"),
        "selection_proposal": owner.selection_proposal.model_dump(mode="json"),
        "producers": owner.provenance.producers.model_dump(mode="json")})


def _owner_source_identity(owner: Any) -> str:
    return digest({"view": owner.library.view_digest, "capture": owner.library.source_view_ref,
        "records": dict(owner.source_records),
        "by_owner": {key: sorted(value) for key, value in owner.by_owner.items()}})


def assessment_covers_attempt(request: Any, old: Any, root: Any, *, roots: Mapping[str, Path]) -> bool:
    """Only the exact completed predecessor may cross the otherwise-blocking frontier."""
    if not isinstance(request, GuideCorrectionRequestV8) or not isinstance(request.work_scope, PublicAssessmentReturnScope):
        return False
    checkpoint = AcceptedComponentCheckpointV1.model_validate_json(canonical_bytes(
        verify_artifact_binding(request.work_scope.accepted_checkpoint, roots).value))
    pending = _pending_attempt(checkpoint, roots=roots)
    if (pending.path != root.path or request.parent_manifest.raw_sha256 != root.manifest_binding.raw_sha256
            or not isinstance(old, GuideCorrectionRequestV8) or not isinstance(old.work_scope, PublicSelectionReturnScope)):
        return False
    if checkpoint.normalization == "accepted_state":
        return (checkpoint.producer_frozen_digest == root.manifest["frozen_digest"]
            and root.manifest["frozen"].get("guide_correction_lineage", {}).get("request_sha256")
                == digest(old.model_dump(mode="json")))
    return (checkpoint.pending_parent_manifest.raw_sha256 == root.manifest_binding.raw_sha256
        and checkpoint.pending_request.canonical_payload_sha256 == digest(old.model_dump(mode="json")))


def persist_component_attempt(run: Any, request: Any, *, owner_accepted: bool, stop_reason: str | None) -> None:
    """Save the actual owner outcome separately from its accepted-input checkpoint."""
    from pipeline.research.guide_correction_contracts import ComponentAttemptRecordV1
    from pipeline.research.guide_owner_inputs import _current_root, owner_producer_binding

    path = run.manifest.get("accepted_component_checkpoints", {}).get(request.page_id)
    if path is None:
        return
    root = _current_root(run)
    phases = []
    operations = []
    verdict = None
    for name in root.files:
        if not name.startswith("editorial/" + request.page_id + "/") or not name.endswith(".json"):
            continue
        value, reference = root.read(name, manifested=True)
        schema = value.get("header", {}).get("schema_version") if isinstance(value, dict) else None
        if schema not in {"PublicSelectionProposal.v1", "PublicSelectionAssessment.v1"}:
            continue
        phases.append(reference)
        operations.append(value["header"]["model_operation_id"])
        if schema == "PublicSelectionAssessment.v1":
            verdict = value["payload"]["disposition"]
    receipt_name = "correction/public-assessment-return.json" if request.kind == "public_assessment_return" else "correction/public-selection-return.json"
    receipt = root.read(receipt_name, manifested=True)[1] if owner_accepted and receipt_name in root.files else None
    record = ComponentAttemptRecordV1(page_id=request.page_id,
        request=owner_producer_binding(run, "correction/request.json"),
        accepted_checkpoint=owner_producer_binding(run, path), native_phases=tuple(phases),
        native_operation_ids=tuple(operations), verdict=verdict,
        state="accepted" if receipt is not None else "rejected" if verdict in {"revise", "blocked"} else "interrupted",
        accepted_component=receipt, stop_reason=stop_reason)
    saved = "correction/component-attempts/" + digest(record.model_dump(mode="json")) + ".json"
    run.save(saved, record.model_dump(mode="json"))
    run.manifest.setdefault("component_attempt_records", {})[request.page_id] = saved
    run.save(saved, record.model_dump(mode="json"))


def _contains_binding_root(value: Any, root_id: str) -> bool:
    if isinstance(value, dict):
        if value.get("root_id") == root_id:
            return True
        return any(_contains_binding_root(child, root_id) for child in value.values())
    return isinstance(value, list) and any(_contains_binding_root(child, root_id) for child in value)



def _checkpoint_roots(state: Any, roots: Mapping[str, Path]) -> dict[str, Path]:
    """Omit unused local import names, never a source/provider/producer namespace."""
    return {key: path for key, path in roots.items()
        if not (key == "correction-seed" or key.startswith("checkpoint-seed-"))
        or _contains_binding_root(state, key)}
