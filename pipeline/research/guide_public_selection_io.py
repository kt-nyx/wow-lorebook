"""Authenticate the public-selection producers against their current source owners.

The assignment-only path authenticates native delivery for common artifact
readers. Only the owner-based path compares the current accepted source, entries
and selected structure before yielding editorial authority to forward/cold work.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from pipeline.contracts.guide_v2 import SHA256
from pipeline.research.guide_authoring import GuideSelection
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_delivery import (
    original_delivery_receipt,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.guide_public_selection import (
    EffectivePublicObligations,
    FunctionalPublicObligation,
    GuidePublicSelection,
    PublicOwnerDependency,
    PublicSelectionAssessment,
    PublicSelectionAssignment,
    PublicSelectionProposal,
    build_public_selection_assignment,
    effective_public_obligations,
    validate_public_selection_assessment,
    validate_public_selection_proposal,
)
from pipeline.research.guide_research import GuideBasis
from pipeline.research.models import EditorialModel
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import canonical_bytes, digest


class PublicSelectionProducerReceipt(EditorialModel):
    schema_version: Literal["guide_public_selection_producers.v1"] = "guide_public_selection_producers.v1"
    assignment_sha256: SHA256
    assignment: GuideArtifactBinding
    proposal: GuideArtifactBinding
    assessment: GuideArtifactBinding
    selection: GuideArtifactBinding


_PUBLIC_SELECTION_CAPABILITY = object()


@dataclass(frozen=True)
class QualifiedPublicSelection:
    assignment: PublicSelectionAssignment
    selection: GuidePublicSelection
    effective: EffectivePublicObligations
    receipt: PublicSelectionProducerReceipt
    owner_checked: bool
    _capability: object
    _snapshot_sha256: str

    def _snapshot(self) -> str:
        return digest({"assignment": self.assignment.model_dump(mode="json"),
            "selection": self.selection.model_dump(mode="json"), "effective": self.effective.packet(),
            "public_brief": self.effective.public_brief.model_dump(mode="json"),
            "public_boundary": self.effective.public_boundary.model_dump(mode="json"),
            "receipt": self.receipt.model_dump(mode="json"), "owner_checked": self.owner_checked})

    def validate(self, *, require_owner: bool = True) -> None:
        if (self._capability is not _PUBLIC_SELECTION_CAPABILITY or self._snapshot() != self._snapshot_sha256
                or (require_owner and not self.owner_checked)):
            raise ValueError("Public selection lacks unchanged qualified current-owner authority")


def _functional_obligations(owner: Any, selection: GuideSelection) -> list[FunctionalPublicObligation]:
    rows = []
    actors = {row.id: row.proposal for row in owner.entries.cast.actors} if owner.entries.cast else {}
    for actor in selection.characters:
        original = actors.get(actor.id)
        if original is None:
            raise ValueError("Public selection lost a qualified selected character")
        proof = {*original.candidate.identity_evidence_ids, *original.presence_evidence_ids,
            *original.identity_disclosure_evidence_ids, *original.presence_disclosure_evidence_ids,
            *(eid for role in original.roles for eid in role.evidence_ids)}
        rows.append(FunctionalPublicObligation(key="current-cast:" + actor.id, kind="current_cast",
            section="characters", statement="Preserve this qualified character, initial relationships and disclosure: " + actor.id,
            evidence_ids=sorted(proof)))
    for landmark in selection.landmarks:
        if landmark.target_guide_id:
            rows.append(FunctionalPublicObligation(key="navigation:" + landmark.target_guide_id, kind="navigation",
                section="landmarks", statement="Keep configured child guide reachable: " + landmark.target_guide_id,
                evidence_ids=[]))
    if selection.parent_zone_id:
        rows.append(FunctionalPublicObligation(key="navigation:" + selection.parent_zone_id, kind="navigation",
            section="identity", statement="Keep configured parent zone link: " + selection.parent_zone_id, evidence_ids=[]))
    entries = owner.entries.story_decisions
    for invitation in selection.story_invitations:
        matches = [entry for group in entries.groups for entry in group.entries if entry.kind == "principal"
            and entry.quest_key == invitation.entry_ref and entry.faction == invitation.faction] if entries else []
        if len(matches) != 1:
            raise ValueError("Public selection requires one qualified selected story opening")
        entry = matches[0]
        conditions = [*entry.prerequisite_dispositions,
            *(entry.access_anchor.prerequisite_dispositions if entry.access_anchor else [])]
        for index, condition in enumerate(conditions):
            if condition.disposition == "mandatory":
                rows.append(FunctionalPublicObligation(key=f"access:{invitation.id}:{index}", kind="access",
                    section="story_invitations", statement=condition.reason, evidence_ids=list(condition.evidence_ids)))
        for index, condition in enumerate(entry.variant_requirement_dispositions):
            if condition.applicability == "applies":
                rows.append(FunctionalPublicObligation(key=f"access-variant:{invitation.id}:{index}", kind="access",
                    section="story_invitations", statement=condition.reason,
                    evidence_ids=sorted({condition.source_evidence_id, *condition.evidence_ids})))
    return list({row.key: row for row in rows}.values())


def public_selection_assignment_from_owner(owner: Any, *, basis: GuideBasis,
        selection: GuideSelection, library: Any) -> PublicSelectionAssignment:
    """One derivation for current/cold paths; planner reads do not change owners."""
    from pipeline.research.guide_authoring import owner_question_maps
    from pipeline.research.guide_owner_inputs import authoring_basis_frame, owner_state
    from pipeline.research.guide_research import effective_basis_obligations
    from pipeline.research.guide_workflow import (
        authoring_basis_with_entry_dispositions,
        qualified_entry_publication_scope,
    )

    owner.validate()
    if (selection.page_id != basis.metadata.id or owner.selection != selection
            or owner.selection_proposal is None):
        raise ValueError("Public selection requires the exact accepted selected page owner")
    expected_basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=library, offered_evidence_ids=set(owner.authorized_original_ids), entries=owner.entries, selection=selection)
    if authoring_basis_frame(expected_basis) != authoring_basis_frame(basis):
        raise ValueError("Public selection basis differs from its accepted source owner and lawful entry dispositions")
    validate_original_records(library, owner.source_records)
    functional = _functional_obligations(owner, selection)
    _, current = owner_question_maps(basis, owner)
    needed = referenced_evidence(basis.brief, basis.boundary, *functional, *current.values())
    if needed - owner.authorized_original_ids:
        raise ValueError("Public selection obligations cite originals outside accepted source/entry owners")
    # Planner-only additions to the shared delivery never become dependencies of
    # this already accepted source/entry decision.
    extended = replace(basis, offered_evidence_ids=frozenset({*basis.offered_evidence_ids, *needed}))
    assignment = build_public_selection_assignment(extended, library=library,
        source_owner_sha256=digest(authoring_basis_frame(basis)),
        entry_owner_sha256=digest({"entries": owner_state(owner.entries),
            "selection": selection.model_dump(mode="json"),
            "selection_proposal": owner.selection_proposal.model_dump(mode="json")}), functional_obligations=functional)
    scoped_basis = effective_basis_obligations(basis.research.model_copy(update={"brief": basis.brief}, deep=True),
        basis.boundary, offered_evidence_ids=extended.offered_evidence_ids)
    scoped = {("basis", row.question_key) for row in scoped_basis.scope_decisions}
    entry_scopes = qualified_entry_publication_scope(basis, owner.selection_proposal.questions,
        entries=owner.entries, selection=selection, library=library, offered_evidence_ids=set(owner.authorized_original_ids))
    scoped.update(("entries", row["retained_question"]["key"]) for row in entry_scopes)
    from pipeline.research.guide_question_dependencies import accepted_roster_question_assessments

    scoped.update((assessment.owner_assessment.question_ref.owner, assessment.owner_assessment.question_ref.key)
        for assessment in accepted_roster_question_assessments(owner))
    assignment.remaining_dependencies = [row.model_copy(deep=True, update={"question": current.get(
        (row.owner, row.question.key), row.question).model_copy(deep=True)}) for row in assignment.remaining_dependencies
        if (row.owner, row.question.key) not in scoped and current.get((row.owner, row.question.key), row.question).status != "resolved"]
    seen = {(row.owner, row.question.key) for row in assignment.remaining_dependencies}
    for (owner_name, key), question in sorted(current.items()):
        if question.material and question.status != "resolved" and (owner_name, key) not in seen and (owner_name, key) not in scoped:
            assignment.remaining_dependencies.append(PublicOwnerDependency(owner=owner_name, question=question.model_copy(deep=True)))
    required = referenced_evidence(assignment.original_brief, assignment.original_boundary,
        *assignment.functional_obligations, *assignment.remaining_dependencies)
    if required - owner.authorized_original_ids:
        raise ValueError("Public selection obligations cite originals outside accepted source/entry owners")
    records = {eid: {key: value for key, value in library.record(eid).items() if key != "pointer"} for eid in sorted(required)}
    validate_original_records(library, records)
    assignment.source_records = list(records.values())
    assignment.envelope.original_delivery = original_delivery_receipt(records)
    return assignment


def public_selection_context_from_owner(owner: Any, *, selection: GuideSelection) -> dict[str, Any]:
    """Show current selected structure and editorial judgments, never new source authority."""
    from pipeline.research.guide_owner_inputs import owner_state

    owner.validate()
    if owner.selection != selection or owner.selection_proposal is None:
        raise ValueError("Public selection context requires the exact accepted selected owner")
    cards = {card.id: card for card in owner.entries.story_cards}
    if any(card.id not in cards for card in selection.story_invitations):
        raise ValueError("Public selection context lost a qualified selected story card")
    inventory = owner.entries.candidate_inventory or owner.basis.inventory
    return {"schema_version": "public_selection_current_context.v1", "page_id": selection.page_id,
        "entry_owner_sha256": digest({"entries": owner_state(owner.entries),
            "selection": selection.model_dump(mode="json"),
            "selection_proposal": owner.selection_proposal.model_dump(mode="json")}),
        "authority": "Accepted host selection, qualified routing and editorial judgments; not original source evidence.",
        "selected_landmarks": [row.model_dump(mode="json") for row in selection.landmarks],
        "selected_characters": [row.model_dump(mode="json") for row in selection.characters],
        "selected_story_cards": [{**row.model_dump(mode="json"), "title": cards[row.id].title}
            for row in selection.story_invitations],
        "story_judgments": [{"key": group.key, "disposition": group.disposition,
            "significance_reason": group.significance_reason} for group in
            (owner.entries.story_decisions.groups if owner.entries.story_decisions else [])],
        "story_candidates": [{"candidate_id": item.id, "candidate_key": item.proposal.key,
            "observed_name": item.proposal.observed_name, "required": item.proposal.required}
            for item in inventory.candidates if item.proposal.kind == "story"]}


def public_selection_producer_receipt(run: Any, *, assignment: PublicSelectionAssignment,
        selection_result: GuidePublicSelection, phase_prefix: str = "guide-public-selection",
        proposal_binding: GuideArtifactBinding | None = None) -> PublicSelectionProducerReceipt:
    from pipeline.research.guide_owner_inputs import _current_root, owner_producer_binding

    page = assignment.envelope.page_id
    directory = f"editorial/{page}/"
    assignment_path = directory + phase_prefix + "-assignment.json"
    run.save(assignment_path, assignment.model_dump(mode="json"))
    root = _current_root(run)
    paths = {"assignment": assignment_path, "proposal": directory + phase_prefix + ".json",
        "assessment": directory + phase_prefix + "-check.json", "selection": directory + phase_prefix + "-accepted.json"}
    bindings = {key: (proposal_binding if key == "proposal" and proposal_binding is not None
        else owner_producer_binding(run, path)) for key, path in paths.items()}
    if root.read(paths["selection"], manifested=True)[0] != selection_result.model_dump(mode="json"):
        raise ValueError("Public selection receipt names another accepted result")
    return PublicSelectionProducerReceipt(assignment_sha256=digest(assignment.model_dump(mode="json")), **bindings)


def _public_selection_review_phases(proposal_ref: GuideArtifactBinding, assessment_ref: GuideArtifactBinding, *,
        assignment: PublicSelectionAssignment, library: Any, roots: Mapping[str, Path],
        native_origins: Mapping[str, str] | None = None,
        current_selection_context: Mapping[str, Any] | None = None) -> tuple[Any, Any]:
    """Authenticate an exact independent pair, including a nonpassing review."""
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_owner_inputs import verify_native_producer

    def artifact(binding):
        root = _Root(binding.root_id, roots[binding.root_id])
        value, actual = root.read(binding.path, manifested=True)
        if actual != binding:
            raise ValueError("Public selection artifact binding changed")
        return root, value

    phases = []
    for binding, model in ((proposal_ref, PublicSelectionProposal), (assessment_ref, PublicSelectionAssessment)):
        root, _ = artifact(binding)
        origin_id = (native_origins or {}).get(root.root_id, root.root_id)
        origin = root if origin_id == root.root_id else _Root(origin_id, roots[origin_id])
        phase = _completed_phase(root, binding.path, origin=origin if origin is not root else None)
        verify_native_producer(origin, phase)
        if (phase.artifact["header"]["schema_version"] != model.__name__ + ".v1"
                or phase.artifact["header"]["subject_id"] != assignment.envelope.page_id):
            raise ValueError("Public selection native producer has another role or page")
        phases.append(phase)
    proposer, assessor = phases
    proposal = PublicSelectionProposal.model_validate(proposer.artifact["payload"])
    assessment = PublicSelectionAssessment.model_validate(assessor.artifact["payload"])
    expected = assignment.model_dump(mode="json")
    context = proposer.packet.get("current_selection_context")
    if context is not None:
        if (not isinstance(context, dict) or context.get("schema_version") != "public_selection_current_context.v1"
                or context.get("page_id") != assignment.envelope.page_id
                or context.get("entry_owner_sha256") != assignment.envelope.entry_owner_sha256
                or current_selection_context is not None and context != dict(current_selection_context)):
            raise ValueError("Public selection current context differs from its accepted selected owner")
        expected["current_selection_context"] = context
    check_expected = {**expected, "proposal": proposal.model_dump(mode="json"),
        "proposal_sha256": digest(proposal.model_dump(mode="json"))}
    if (proposer.packet != expected or assessor.packet != check_expected
            or proposer.artifact["header"]["model_operation_id"] == assessor.artifact["header"]["model_operation_id"]):
        raise ValueError("Public selection is not its exact independent native proposal/check")
    proposer_originals, assessor_originals = phase_original_records(proposer), phase_original_records(assessor)
    validate_original_records(library, proposer_originals)
    validate_original_records(library, assessor_originals)
    base_ids = {row["evidence_id"] for row in assignment.source_records}
    if (base_ids | referenced_evidence(proposal)) - proposer_originals.keys() or (
            base_ids | referenced_evidence(proposal, assessment)) - assessor_originals.keys():
        raise ValueError("Public selection proof was not actually delivered as original text")
    validate_public_selection_proposal(proposal, assignment=assignment, offered_evidence_ids=set(proposer_originals))
    validate_public_selection_assessment(assessment, proposal=proposal, assignment=assignment,
        offered_evidence_ids=set(assessor_originals))
    return proposer, assessor


def qualify_public_selection_review(proposal_ref: GuideArtifactBinding, assessment_ref: GuideArtifactBinding, *,
        assignment: PublicSelectionAssignment, library: Any, roots: Mapping[str, Path],
        native_origins: Mapping[str, str] | None = None,
        current_selection_context: Mapping[str, Any] | None = None) -> tuple[PublicSelectionProposal, PublicSelectionAssessment]:
    """Yield advisory feedback only after authenticating both actual native roles."""
    proposer, assessor = _public_selection_review_phases(proposal_ref, assessment_ref, assignment=assignment,
        library=library, roots=roots, native_origins=native_origins, current_selection_context=current_selection_context)
    return (PublicSelectionProposal.model_validate(proposer.artifact["payload"]),
        PublicSelectionAssessment.model_validate(assessor.artifact["payload"]))


def qualify_public_selection_assignment(receipt: PublicSelectionProducerReceipt, *, assignment: PublicSelectionAssignment,
        library: Any, roots: Mapping[str, Path], native_origins: Mapping[str, str] | None = None,
        current_selection_context: Mapping[str, Any] | None = None) -> QualifiedPublicSelection:
    """Authenticate native decisions/deliveries; current-owner check is separate."""
    from pipeline.research.guide_correction_inputs import _Root

    if receipt.assignment_sha256 != digest(assignment.model_dump(mode="json")):
        raise ValueError("Public selection receipt binds another current assignment")

    def artifact(binding):
        value, actual = _Root(binding.root_id, roots[binding.root_id]).read(binding.path, manifested=True)
        if actual != binding:
            raise ValueError("Public selection artifact binding changed")
        return value

    if artifact(receipt.assignment) != assignment.model_dump(mode="json"):
        raise ValueError("Public selection assignment differs from its authenticated artifact")
    selection = GuidePublicSelection.model_validate(artifact(receipt.selection))
    proposer, assessor = _public_selection_review_phases(receipt.proposal, receipt.assessment,
        assignment=assignment, library=library, roots=roots, native_origins=native_origins,
        current_selection_context=current_selection_context)
    if (proposer.artifact["payload"] != selection.proposal.model_dump(mode="json")
            or assessor.artifact["payload"] != selection.independent_assessment.model_dump(mode="json")):
        raise ValueError("Public selection is not its exact independent native proposal/check")
    effective = effective_public_obligations(selection, assignment=assignment, library=library,
        proposer_originals=phase_original_records(proposer), assessor_originals=phase_original_records(assessor))
    result = QualifiedPublicSelection(assignment, selection, effective, receipt, False, _PUBLIC_SELECTION_CAPABILITY, "")
    return replace(result, _snapshot_sha256=result._snapshot())


def qualify_public_selection(receipt: PublicSelectionProducerReceipt, *, owner: Any, basis: GuideBasis,
        selection: GuideSelection, library: Any, roots: Mapping[str, Path],
        native_origins: Mapping[str, str] | None = None) -> QualifiedPublicSelection:
    assignment = public_selection_assignment_from_owner(owner, basis=basis, selection=selection, library=library)
    result = qualify_public_selection_assignment(receipt, assignment=assignment, library=library,
        roots=roots, native_origins=native_origins,
        current_selection_context=public_selection_context_from_owner(owner, selection=selection))
    result = replace(result, owner_checked=True, _snapshot_sha256="")
    return replace(result, _snapshot_sha256=result._snapshot())



class PublicSelectionReturnReceipt(EditorialModel):
    schema_version: Literal["public_selection_return_receipt.v1"] = "public_selection_return_receipt.v1"
    authority: GuideArtifactBinding
    scope_sha256: SHA256
    assignment_identity_sha256: SHA256
    new_pair_permission: GuideArtifactBinding
    producers: PublicSelectionProducerReceipt


@dataclass(frozen=True)
class PublicSelectionReturnInputs:
    inputs: Any
    scope: Any
    assignment: PublicSelectionAssignment
    current_context: Mapping[str, Any]
    prior_proposal: PublicSelectionProposal
    prior_assessment: PublicSelectionAssessment
    permission: Any


_PUBLIC_RETURN_CAPABILITY = object()


@dataclass(frozen=True)
class QualifiedPublicSelectionReturn:
    context: PublicSelectionReturnInputs
    public: QualifiedPublicSelection
    receipt: PublicSelectionReturnReceipt
    _capability: object
    _digest: str

    @property
    def ready(self) -> bool:
        return True

    def _snapshot(self) -> str:
        return digest({"scope": self.context.scope.model_dump(mode="json"),
            "public": self.public._snapshot(), "receipt": self.receipt.model_dump(mode="json")})

    def validate(self) -> None:
        self.context.inputs.owner_inputs.validate()
        self.public.validate()
        if self._capability is not _PUBLIC_RETURN_CAPABILITY or self._digest != self._snapshot():
            raise ValueError("Public return requires its actual qualified immutable pair")


def public_return_assignment_identity(assignment: PublicSelectionAssignment) -> str:
    """Source/selection content, not a capability, alias, approval or profile hash."""
    value = assignment.model_dump(mode="json")
    records = value.pop("source_records")
    value["source_records"] = sorted(({k: v for k, v in row.items() if k != "pointer"}
        for row in records), key=lambda row: row["evidence_id"])
    return digest(value)


def public_return_scope_core(scope: Any) -> str:
    return digest(scope.model_dump(mode="json", exclude={"new_pair_permission"}))


def validate_public_meaning_revision(proposal: PublicSelectionProposal, context: PublicSelectionReturnInputs) -> None:
    before = context.prior_proposal.model_dump(mode="json")
    after = proposal.model_dump(mode="json")
    if [row["obligation_id"] for row in before["decisions"]] != [row["obligation_id"] for row in after["decisions"]]:
        raise ValueError("Public return changed decision identities or order")
    for old, new in zip(before["decisions"], after["decisions"], strict=True):
        if old["obligation_id"] in context.scope.editable_meaning_revisions:
            if (new["public_meaning"] is None or old["public_meaning"] is None
                    or new["public_meaning"]["section"] != old["public_meaning"]["section"]):
                raise ValueError("Public return changed its selected meaning section or choice")
            old, new = dict(old), dict(new)
            old.pop("public_meaning")
            new.pop("public_meaning")
        if old != new:
            raise ValueError("Public return changed an unowned decision field")


def _public_return_context(inputs: Any, scope: Any, *,
        roots: Mapping[str, Path] | None = None) -> PublicSelectionReturnInputs:
    from pipeline.research.guide_correction_contracts import (
        PublicSelectionPairPermission,
        PublicSelectionReturnScope,
        verify_artifact_binding,
    )

    if not isinstance(scope, PublicSelectionReturnScope):
        raise ValueError("Public return requires its strict typed scope")
    owner = inputs.owner_inputs
    owner.validate()
    roots = inputs.artifact_roots if roots is None else roots
    for name in ("entries", "selection_proposal", "selection"):
        if owner.provenance is None or getattr(scope, name) != getattr(owner.provenance.producers, name):
            raise ValueError("Public return changed its exact accepted " + name + " producer")
        verify_artifact_binding(getattr(scope, name), roots)
    assignment = public_selection_assignment_from_owner(owner, basis=_public_return_basis(inputs),
        selection=owner.selection, library=inputs.library)
    if (verify_artifact_binding(scope.assignment, roots).value != assignment.model_dump(mode="json")
            or scope.assignment_identity_sha256 != public_return_assignment_identity(assignment)):
        raise ValueError("Public return changed its exact current assignment or latest prior pair")
    context = public_selection_context_from_owner(owner, selection=owner.selection)
    proposal, assessment = qualify_public_selection_review(scope.prior_proposal, scope.prior_assessment,
        assignment=assignment, library=inputs.library, roots=roots,
        native_origins=owner.provenance.native_origins, current_selection_context=context)
    if (assessment.disposition != "revise" or not assessment.source_authorities_compatible
            or any(not row.opening_safe or not row.context_and_qualification_preserved for row in assessment.decisions)):
        raise ValueError("Public return requires safe compatible rejected meanings, not a source or opening override")
    rejected = {row.obligation_id for row in assessment.decisions
        if not row.source_supported or not row.necessary_meaning_preserved}
    revisions = {row.obligation_id: digest(row.model_dump(mode="json")) for row in proposal.decisions
        if row.obligation_id in rejected}
    if (not rejected or dict(scope.editable_meaning_revisions) != revisions
            or any(row.public_meaning is None for row in proposal.decisions if row.obligation_id in rejected)):
        raise ValueError("Public return must bind all and only the actual rejected selected meanings")
    permission = PublicSelectionPairPermission.model_validate_json(
        canonical_bytes(verify_artifact_binding(scope.new_pair_permission, roots).value))
    if permission.page_id != inputs.page_id or permission.scope_core_sha256 != public_return_scope_core(scope):
        raise ValueError("Public return lacks its exact separately reviewed new-pair permission")
    return PublicSelectionReturnInputs(inputs, scope, assignment, context, proposal, assessment, permission)



def validate_public_selection_return_scope(inputs: Any, scope: Any, *,
        roots: Mapping[str, Path] | None = None) -> PublicSelectionReturnInputs:
    from pipeline.research.guide_correction_inputs import prewriting_public_reassessment_checkpoint

    prior, _, _ = prewriting_public_reassessment_checkpoint(inputs, _allow_rejected_meanings=True)
    if scope.prior_proposal != prior.prior_proposal or scope.prior_assessment != prior.prior_assessment:
        raise ValueError("Public return changed its exact latest rejected pair")
    return _public_return_context(inputs, scope, roots=roots)


def public_return_permission_parties(auth: Any, review: Any, *, scope: Any,
        roots: Mapping[str, Path]) -> tuple[str, str, str]:
    """Follow exact technical predecessors to the unchanged original pair grant."""
    from pipeline.research.guide_correction_contracts import (
        ComponentWorkAuthorization,
        ComponentWorkReview,
        GuideCorrectionRequestV8,
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_inputs import _Root

    seen = set()
    while auth.transition is not None:
        transition = auth.transition
        reference = transition.prior_attempt_manifest
        key = (reference.root_id, reference.raw_sha256)
        if transition.kind != "retry_unaccepted" or key in seen:
            raise ValueError("Public pair permission has an invalid technical predecessor")
        seen.add(key)
        prior = _Root(reference.root_id, roots[reference.root_id])
        old = parse_correction_request_json(canonical_bytes(prior.read("correction/request.json", manifested=True)[0]))
        oldauth, auth_ref = prior.read("correction/component-work-authority.json", manifested=True)
        oldreview, review_ref = prior.read("correction/component-work-review.json", manifested=True)
        oldauth, oldreview = (ComponentWorkAuthorization.model_validate_json(canonical_bytes(oldauth)),
            ComponentWorkReview.model_validate_json(canonical_bytes(oldreview)))
        metadata = prior.manifest["frozen"].get("guide_component_work", {})
        if (prior.manifest_binding != reference or not isinstance(old, GuideCorrectionRequestV8)
                or old.kind != "public_selection_return" or old.work_scope != scope
                or digest(old.model_dump(mode="json")) != transition.prior_request_sha256
                or old.work_authorization.raw_sha256 != auth_ref.raw_sha256 or old.work_review.raw_sha256 != review_ref.raw_sha256
                or metadata.get("request_sha256") != transition.prior_request_sha256
                or metadata.get("authority_raw_sha256") != auth_ref.raw_sha256 or metadata.get("review_raw_sha256") != review_ref.raw_sha256
                or oldauth.work_identity_sha256 != auth.work_identity_sha256
                or oldauth.work_scope_sha256 != digest(scope.model_dump(mode="json"))
                or oldauth.execution_sha256 != digest(old.execution.model_dump(mode="json"))
                or (oldreview.authorization_raw_sha256, oldreview.work_scope_sha256, oldreview.work_identity_sha256,
                    oldreview.execution_sha256, oldreview.implementer_id, oldreview.verdict)
                    != (auth_ref.raw_sha256, oldauth.work_scope_sha256, oldauth.work_identity_sha256,
                        oldauth.execution_sha256, oldauth.implementer_id, "GO")):
            raise ValueError("Public pair permission changed its original manifested authority or review")
        auth, review = oldauth, oldreview
    if auth.inherited_public_pairs_remaining != 0 or auth.max_public_pairs != 1:
        raise ValueError("Public pair permission lacks its original additional-one grant")
    return auth.authorizer_id, review.reviewer_id, auth.implementer_id


def _public_return_authority(context: PublicSelectionReturnInputs, authority: GuideArtifactBinding,
        roots: Mapping[str, Path]) -> Any:
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV8,
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_inputs import _Root

    root = _Root(authority.root_id, roots[authority.root_id])
    raw, actual = root.read(authority.path, manifested=True)
    request = parse_correction_request_json(canonical_bytes(raw))
    if (authority != actual or authority.path != "correction/request.json"
            or not isinstance(request, GuideCorrectionRequestV8) or request.work_scope != context.scope
            or root.manifest["frozen"].get("guide_correction_lineage", {}).get("request_sha256") != digest(raw)):
        raise ValueError("Public return lacks its exact admitted current request")
    from pipeline.research.guide_correction_contracts import (
        ComponentWorkAuthorization,
        ComponentWorkReview,
    )
    auth_value, auth_ref = root.read("correction/component-work-authority.json", manifested=True)
    auth = ComponentWorkAuthorization.model_validate(auth_value)
    current = root.manifest["frozen"].get("guide_component_work", {})
    permission = context.permission
    review = ComponentWorkReview.model_validate_json(canonical_bytes(
        root.read("correction/component-work-review.json", manifested=True)[0]))
    retained_pair = auth.transition is not None and auth.transition.kind == "retry_unaccepted"
    parties = public_return_permission_parties(auth, review, scope=context.scope, roots=roots)
    if (auth_ref.raw_sha256 != request.work_authorization.raw_sha256
            or current.get("request_sha256") != digest(raw)
            or current.get("scope_sha256") != digest(context.scope.model_dump(mode="json"))
            or current.get("additional_public_pairs") != (0 if retained_pair else 1)
            or current.get("inherited_public_pairs_available") != (1 if retained_pair else 0)
            or current.get("new_public_pair_permission") != context.scope.new_pair_permission.model_dump(mode="json")
            or auth.inherited_public_pairs_remaining != (1 if retained_pair else 0) or auth.max_public_pairs != 1
            or parties != (permission.authorizer_id, permission.reviewer_id, permission.implementer_id)):
        raise ValueError("Public return lacks its exact admitted additional one-pair permission")
    return root


def qualify_public_selection_return(inputs: Any, scope: Any, *, receipt: Any,
        roots: Mapping[str, Path], library: Any, authority_binding: GuideArtifactBinding) -> QualifiedPublicSelectionReturn:
    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_correction_inputs import _Root

    if library is not inputs.library:
        raise ValueError("Public return changed its qualified source reader")
    context = _public_return_context(inputs, scope, roots=roots)
    saved = PublicSelectionReturnReceipt.model_validate(receipt)
    transaction = _public_return_authority(context, authority_binding, roots)
    if (saved.authority != authority_binding or saved.scope_sha256 != digest(scope.model_dump(mode="json"))
            or saved.assignment_identity_sha256 != scope.assignment_identity_sha256
            or saved.new_pair_permission != scope.new_pair_permission):
        raise ValueError("Public return receipt changed its exact authority or assignment")
    phases = _public_selection_review_phases(saved.producers.proposal, saved.producers.assessment,
        assignment=context.assignment, library=library, roots=roots,
        native_origins=inputs.owner_inputs.provenance.native_origins,
        current_selection_context=context.current_context)
    for ref, phase, role in zip((saved.producers.proposal, saved.producers.assessment), phases,
            (inputs.page_id + "-research", inputs.page_id + "-boundary"), strict=True):
        root = _Root(ref.root_id, roots[ref.root_id])
        request = root.read("model-operations/" + phase.artifact["header"]["model_operation_id"] + "/codex-request.json")[0]
        if root.path != transaction.path or request.get("role") != role:
            raise ValueError("Public return must use two actual current independently assigned native roles")
    proposal = PublicSelectionProposal.model_validate(phases[0].artifact["payload"])
    validate_public_meaning_revision(proposal, context)
    public = qualify_public_selection(saved.producers, owner=inputs.owner_inputs,
        basis=_public_return_basis(inputs), selection=inputs.selection,
        library=library, roots=roots, native_origins=inputs.owner_inputs.provenance.native_origins)
    verify_artifact_binding(scope.new_pair_permission, roots)
    value = QualifiedPublicSelectionReturn(context, public, saved, _PUBLIC_RETURN_CAPABILITY, "")
    return replace(value, _digest=value._snapshot())


def _public_return_basis(inputs: Any) -> GuideBasis:
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    owner = inputs.owner_inputs
    return authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=inputs.library, offered_evidence_ids=set(owner.authorized_original_ids),
        entries=owner.entries, selection=owner.selection)


def run_public_selection_return(run: Any, inputs: Any, scope: Any, *,
        authority_binding: GuideArtifactBinding, artifact_roots: Mapping[str, Path]) -> QualifiedPublicSelectionReturn:
    from pipeline.research.guide_owner_inputs import _current_root
    from pipeline.research.guide_public_selection import run_public_selection

    root = _current_root(run)
    roots = {**artifact_roots, root.root_id: root.path}
    context = validate_public_selection_return_scope(inputs, scope, roots=roots)
    _public_return_authority(context, authority_binding, roots)
    selected, _, prefix = run_public_selection(run, assignment=context.assignment,
        initial_feedback=(context.prior_proposal, context.prior_assessment), max_pairs=2,
        current_selection_context=context.current_context,
        proposal_guard=lambda proposal: validate_public_meaning_revision(proposal, context),
        revision_scope={"editable_meaning_revisions": dict(scope.editable_meaning_revisions),
            "assignment_identity_sha256": scope.assignment_identity_sha256})
    producers = public_selection_producer_receipt(run, assignment=context.assignment,
        selection_result=selected, phase_prefix=prefix)
    receipt = PublicSelectionReturnReceipt(authority=authority_binding,
        scope_sha256=digest(scope.model_dump(mode="json")), assignment_identity_sha256=scope.assignment_identity_sha256,
        new_pair_permission=scope.new_pair_permission, producers=producers)
    run.save("correction/public-selection-return.json", receipt.model_dump(mode="json"))
    qualified = qualify_public_selection_return(inputs, scope, receipt=receipt.model_dump(mode="json"),
        roots=roots, library=inputs.library, authority_binding=authority_binding)
    run.save(f"editorial/{inputs.page_id}/guide-public-selection-producers.json", producers.model_dump(mode="json"))
    return qualified


def qualify_public_return_commit(owner: Any, binding: GuideArtifactBinding, *,
        roots: Mapping[str, Path], library: Any) -> QualifiedPublicSelectionReturn:
    """Replay an explicitly committed public return from its declared owner context."""
    from types import SimpleNamespace

    from pipeline.research.guide_correction_contracts import (
        parse_correction_request_json,
        verify_artifact_binding,
    )
    from pipeline.research.guide_correction_inputs import _Root

    value = verify_artifact_binding(binding, roots).value
    receipt = PublicSelectionReturnReceipt.model_validate(value)
    root = _Root(binding.root_id, roots[binding.root_id])
    authority_root = _Root(receipt.authority.root_id, roots[receipt.authority.root_id])
    if binding.path != "correction/public-selection-return.json" or root.path != authority_root.path:
        raise ValueError("Public return commit belongs to another transaction")
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(receipt.authority, roots).value))
    inputs = SimpleNamespace(owner_inputs=owner, page_id=owner.selection.page_id, library=library,
        selection=owner.selection, artifact_roots=roots)
    return qualify_public_selection_return(inputs, request.work_scope, receipt=value, roots=roots,
        library=library, authority_binding=receipt.authority)
