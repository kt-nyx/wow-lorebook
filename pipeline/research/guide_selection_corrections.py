"""Settle explicit rank-only selection obligations without answering the rank.

The correction loader owns artifact/receipt admission. This module is pure: it
checks that admitted records still describe the same page, originals and cast,
then re-runs ordinary selection validation. No prose or publication approval is
created here. Imports of the live selection layer stay local so its coverage
contract can later import SelectionRankObligation without a circular import.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import Field, TypeAdapter, model_validator

from pipeline.contracts.guide_v2 import SHA256, InstanceGuideV2
from pipeline.research.guide_cast import (
    RankQuestionBinding,
    provisional_rank_question_keys,
    validate_rank_coverage_decisions,
)
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.library import SourceLibrary
from pipeline.research.models import EditorialModel, Text
from pipeline.research.runtime import digest
from pipeline.research.wire import expand_source_records

if TYPE_CHECKING:
    from pipeline.research.guide_authoring import GuideSelection
    from pipeline.research.guide_cast import FinalizedCast
    from pipeline.research.guide_entries import GuideEntries, SelectionProposal
    from pipeline.research.guide_research import GuideBasis
    from pipeline.research.guide_review import GuideSourceReview
    from pipeline.research.models import Question


class SelectionRankObligation(EditorialModel):
    """A section's pending review, distinct from a missing actor or known rank."""

    kind: Literal["encounter_rank_only"] = "encounter_rank_only"
    row_key: Text
    pending_sha256: SHA256
    question_bindings: list[RankQuestionBinding] = Field(min_length=1)
    state: Literal["pending", "discharged"] = "pending"
    approval_sha256: SHA256 | None = None

    @model_validator(mode="after")
    def discharge_requires_exact_approval(self) -> Self:
        if (self.state == "discharged") != (self.approval_sha256 is not None):
            raise ValueError("Only a discharged rank obligation may name its exact approval")
        keys = [item.question_key for item in self.question_bindings]
        if len(set(keys)) != len(keys):
            raise ValueError("Rank obligation duplicates a question revision")
        return self


class RankApprovalDelivery(EditorialModel):
    """Exact review delivery admitted by the caller's artifact/receipt verifier.

    qualified_delivery_raw_sha256 binds that verified receipt's raw file bytes;
    this value is not a self-issued assertion that a model received evidence.
    The central correction request must bind this same admitted record.
    """

    qualified_delivery_raw_sha256: SHA256
    source_packet_sha256: SHA256
    source_snapshot_sha256: SHA256
    delivered_evidence_ids: list[Text] = Field(min_length=1)
    delivered_document_ids: list[Text] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_delivery(self) -> Self:
        for values in (self.delivered_evidence_ids, self.delivered_document_ids):
            if len(set(values)) != len(values):
                raise ValueError("Rank review delivery repeats an identity")
        return self


class RankSelectionBindings(EditorialModel):
    original_proposal_payload_sha256: SHA256
    parent_proposal_sha256: SHA256
    parent_selection_sha256: SHA256
    page_sha256: SHA256
    cast_sha256: SHA256
    pending_rank_sha256: SHA256
    questions_sha256: SHA256
    basis_state_sha256: SHA256
    entries_state_sha256: SHA256
    source_review_sha256: SHA256
    review_delivery_sha256: SHA256
    source_reader_view_sha256: SHA256 | None
    source_capture_view_sha256: SHA256 | None
    source_document_registry_sha256: SHA256


class RankSelectionReconciliation(EditorialModel):
    """Fresh, scoped mapping of factual membership and rank-only obligations.

    Legacy complete/reason fields never manufacture this record. The admitted
    correction request must authorize this exact selection-owned reconciliation.
    """

    schema_version: Literal["rank_selection_reconciliation.v1"] = "rank_selection_reconciliation.v1"
    bindings: RankSelectionBindings
    section: Literal["characters"] = "characters"
    parent_coverage_sha256: SHA256
    factual_membership_complete: Literal[True]
    provisional_obligations: list[SelectionRankObligation] = Field(min_length=1)
    discharge_row_keys: list[Text] = Field(min_length=1)
    successor_coverage_reason: Text

    @model_validator(mode="after")
    def scoped_pending_rows(self) -> Self:
        keys = [item.row_key for item in self.provisional_obligations]
        if len(set(keys)) != len(keys) or len(set(self.discharge_row_keys)) != len(self.discharge_row_keys):
            raise ValueError("Rank reconciliation duplicates an obligation or requested row")
        if set(self.discharge_row_keys) - set(keys):
            raise ValueError("Rank reconciliation requests a row without an explicit obligation")
        if any(item.state != "pending" for item in self.provisional_obligations):
            raise ValueError("A fresh rank reconciliation must retain pending original obligations")
        return self


class RankSelectionReceipt(EditorialModel):
    schema_version: Literal["rank_selection_receipt.v1"] = "rank_selection_receipt.v1"
    reconciliation_sha256: SHA256
    parent_bindings: RankSelectionBindings
    successor_proposal_sha256: SHA256
    successor_selection_sha256: SHA256
    successor_obligations: list[SelectionRankObligation]
    preserved_page_sha256: SHA256
    preserved_cast_sha256: SHA256
    preserved_questions_sha256: SHA256
    binding_only_revalidation: Literal[True] = True
    prose_changed: Literal[False] = False
    rank_answers_changed: Literal[False] = False
    character_choices_changed: Literal[False] = False
    writing_calls: Literal[0] = 0
    fresh_whole_guide_review_required: Literal[True] = True
    publication_approved: Literal[False] = False
    remaining_gaps: list[Text]


class HostRankSelectionDerivation(EditorialModel):
    """Host-derived selection, never a native SelectionProposal submission.

    The loader authenticates the reconciliation producer and its full original
    context separately. These digests bind the deterministic domain derivation;
    they cannot grant source, approval, lifecycle or publication authority.
    """

    schema_version: Literal["host_rank_selection_derivation.v1"] = "host_rank_selection_derivation.v1"
    producer_phase: GuideArtifactBinding
    producer_payload_sha256: SHA256
    payload: dict[str, Any]
    payload_sha256: SHA256
    selection: dict[str, Any]
    selection_sha256: SHA256
    receipt: RankSelectionReceipt
    receipt_sha256: SHA256


@dataclass(frozen=True)
class ReconciledRankSelection:
    proposal: SelectionProposal
    selection: GuideSelection
    receipt: RankSelectionReceipt
    owner_inputs: Any = None


@dataclass(frozen=True)
class HostRankDischarge:
    """In-memory host context, deliberately absent from native payload schemas.

    Persist the ordinary receipt, then requalify its original inputs on replay.
    This context is not deserialized from a receipt or a pending/discharged flag.
    """

    reconciliation: RankSelectionReconciliation
    reconciliation_sha256: str
    original_context: Mapping[str, Any]
    qualified_receipt_sha256: str
    successor_proposal_payload: Mapping[str, Any]
    successor_proposal_payload_sha256: str


def pending_selection_rank_obligations(
    cast: FinalizedCast | None, questions: Collection[Question],
) -> list[SelectionRankObligation]:
    """Generate bookkeeping from actual independent pending rows, never prose."""
    if cast is None:
        return []
    provisional_rank_question_keys(cast, questions)
    rows = [item.row_key for item in cast.pending_rank_coverage]
    if len(set(rows)) != len(rows):
        raise ValueError("Independent cast repeats a pending rank row")
    return [SelectionRankObligation(row_key=item.row_key,
        pending_sha256=digest(item.model_dump(mode="json")),
        question_bindings=deepcopy(item.question_bindings)) for item in cast.pending_rank_coverage]


def pending_selection_rank_context(cast: FinalizedCast | None, questions: Collection[Question]) -> dict[str, Any] | None:
    """Give the selector exact host hashes; models must not calculate hidden-proof digests."""
    obligations = pending_selection_rank_obligations(cast, questions)
    if not obligations:
        return None
    assert cast is not None
    return {"schema_version": "host_pending_selection_rank.v1",
        "cast_sha256": digest(cast.model_dump(mode="json")),
        "obligations": [item.model_dump(mode="json") for item in obligations],
        "note": "These exact hashes bind private host bookkeeping, not lore or rank approval. Copy these pending obligations or leave provisional_obligations empty for the host to fill and verify. Original rank questions remain unchanged and unresolved; this metadata does not certify section completeness."}


def validate_pending_selection_rank_obligations(
    obligations: Collection[SelectionRankObligation], *, cast: FinalizedCast | None,
    questions: Collection[Question], require_current_rows: bool = False,
) -> list[SelectionRankObligation]:
    """Native proposals can record pending work; they cannot issue discharge."""
    rows = [SelectionRankObligation.model_validate(item.model_dump(mode="json")) for item in obligations]
    expected = pending_selection_rank_obligations(cast, questions)
    if not rows and not require_current_rows:
        return []  # Explicit historical absence does not manufacture typed obligations.
    if (len({item.row_key for item in rows}) != len(rows)
            or {item.row_key: item for item in rows} != {item.row_key: item for item in expected}):
        raise ValueError("Selection must retain exact pending-only rank obligations")
    return rows


def qualify_host_rank_discharge(
    reconciliation: RankSelectionReconciliation, **context: Any,
) -> HostRankDischarge:
    """Re-run exact approval/source validation before issuing host-only context."""
    result = reconcile_rank_coverage_selection(reconciliation, **context)
    payload = result.proposal.model_dump(mode="json")
    for row in payload["coverage"]:
        if row["section"] == "characters":
            row["provisional_obligations"] = [item.model_dump(mode="json")
                for item in reconciliation.provisional_obligations]
    retained = deepcopy({key: value for key, value in context.items() if key != "library"})
    return HostRankDischarge(deepcopy(reconciliation), digest(reconciliation.model_dump(mode="json")),
        retained, digest(result.receipt.model_dump(mode="json")), deepcopy(payload), digest(payload))


def validate_host_rank_discharge(
    discharge: HostRankDischarge, *, proposal_payload: Mapping[str, Any], basis: GuideBasis,
    entries: GuideEntries, library: SourceLibrary,
) -> list[SelectionRankObligation]:
    """Finalizer hook: reauthenticate actual originals/approvals and exact inputs."""
    if (digest(discharge.reconciliation.model_dump(mode="json")) != discharge.reconciliation_sha256
            or digest(dict(discharge.successor_proposal_payload)) != discharge.successor_proposal_payload_sha256
            or digest(dict(proposal_payload)) != discharge.successor_proposal_payload_sha256):
        raise ValueError("Host rank discharge changed its exact reconciliation or successor proposal")
    context = {**discharge.original_context, "basis": basis, "entries": entries, "library": library}
    result = reconcile_rank_coverage_selection(discharge.reconciliation, **context)
    if digest(result.receipt.model_dump(mode="json")) != discharge.qualified_receipt_sha256:
        raise ValueError("Host rank discharge no longer reproduces its qualified receipt")
    rows = [SelectionRankObligation.model_validate(row)
            for coverage in proposal_payload["coverage"] if coverage["section"] == "characters"
            for row in coverage.get("provisional_obligations", [])]
    validate_pending_selection_rank_obligations(rows, cast=entries.cast,
        questions=result.proposal.questions, require_current_rows=True)
    return [item.model_copy(deep=True) for item in result.receipt.successor_obligations]


def finalize_host_rank_discharge(
    discharge: HostRankDischarge, *, basis: GuideBasis, entries: GuideEntries, library: SourceLibrary,
) -> ReconciledRankSelection:
    """Integration seam once SelectionCoverage/finalizer hooks are installed."""
    from pipeline.research.guide_entries import (
        SelectionCoverage,
        SelectionProposal,
        finalize_selection,
    )

    if "provisional_obligations" not in SelectionCoverage.model_fields:
        raise ValueError("Rank selection finalizer integration is not installed")
    obligations = validate_host_rank_discharge(discharge, proposal_payload=discharge.successor_proposal_payload,
        basis=basis, entries=entries, library=library)
    proposal = SelectionProposal.model_validate(dict(discharge.successor_proposal_payload))
    finalizer: Any = finalize_selection
    selection = finalizer(proposal, basis=basis, entries=entries, library=library, rank_discharge=discharge)
    qualified = reconcile_rank_coverage_selection(discharge.reconciliation,
        **{**discharge.original_context, "basis": basis, "entries": entries, "library": library})
    receipt = qualified.receipt.model_copy(update={
        "successor_proposal_sha256": digest(proposal.model_dump(mode="json")),
        "successor_selection_sha256": digest(selection.model_dump(mode="json")),
        "successor_obligations": obligations, "remaining_gaps": list(selection.inventory_gaps),
    })
    return ReconciledRankSelection(proposal, selection, receipt)


def _rank_selection_derivation(
    reconciliation: RankSelectionReconciliation, **context: Any,
) -> ReconciledRankSelection:
    """Replay existing exact-source qualification and the whole finalizer."""
    discharge = qualify_host_rank_discharge(reconciliation, **context)
    result = finalize_host_rank_discharge(discharge, basis=context["basis"],
        entries=context["entries"], library=context["library"])
    if (result.receipt.preserved_page_sha256 != digest(context["page"].model_dump(mode="json"))
            or _public_structure(result.selection) != _public_structure(context["parent_selection"])):
        raise ValueError("Rank derivation changed preserved prose or public structure")
    return result


def _rank_derivation_record(
    result: ReconciledRankSelection, reconciliation: RankSelectionReconciliation,
    producer_phase: GuideArtifactBinding,
) -> HostRankSelectionDerivation:
    payload = result.proposal.model_dump(mode="json")
    selection = result.selection.model_dump(mode="json")
    return HostRankSelectionDerivation(producer_phase=producer_phase,
        producer_payload_sha256=digest(reconciliation.model_dump(mode="json")),
        payload=payload, payload_sha256=digest(payload), selection=selection,
        selection_sha256=digest(selection), receipt=result.receipt,
        receipt_sha256=digest(result.receipt.model_dump(mode="json")))


def make_rank_selection_derivation(
    reconciliation: RankSelectionReconciliation, *, producer_phase: GuideArtifactBinding,
    **qualified_context: Any,
) -> HostRankSelectionDerivation:
    """Describe a host result from an independently authenticated native producer.

    No file is read or written here. Callers must authenticate producer_phase and
    every original context dependency before persisting this as a real result.
    An offline synthetic reconciliation is not a native producer.
    """
    result = _rank_selection_derivation(reconciliation, **qualified_context)
    return _rank_derivation_record(result, reconciliation, producer_phase)


def verify_rank_selection_derivation(
    derivation: HostRankSelectionDerivation | Mapping[str, Any],
    reconciliation: RankSelectionReconciliation, *, producer_phase: GuideArtifactBinding,
    **qualified_context: Any,
) -> ReconciledRankSelection:
    """Reproduce the complete host result, not merely its self-declared hashes."""
    retained = HostRankSelectionDerivation.model_validate(derivation)
    result = _rank_selection_derivation(reconciliation, **qualified_context)
    expected = _rank_derivation_record(result, reconciliation, producer_phase)
    if retained.model_dump(mode="json") != expected.model_dump(mode="json"):
        raise ValueError("Saved rank derivation differs from its exact qualified producer and result")
    return result


def selection_rank_obligation_gaps(obligations: Collection[SelectionRankObligation]) -> list[str]:
    """Project typed unsettled work; never recognize or delete old gap prose."""
    return ["Unsettled rank-only selection obligation: " + item.row_key
            for item in obligations if item.state == "pending"]


@dataclass(frozen=True)
class ProvisionalRankDrafting:
    """Drafting-only view of exact unknown rank; it grants no approval or discharge."""

    question_versions: Mapping[tuple[str, str], str]
    selection_sha256: str
    cast_sha256: str
    obligations: tuple[SelectionRankObligation, ...]

    def packet(self) -> dict[str, Any]:
        return {"schema_version": "provisional_rank_drafting.v1", "selection_sha256": self.selection_sha256,
            "cast_sha256": self.cast_sha256, "pending_obligations": [row.model_dump(mode="json") for row in self.obligations],
            "pending_questions": [{"owner": owner, "key": key, "question_sha256": version}
                for (owner, key), version in sorted(self.question_versions.items())],
            "instruction": "These exact rank questions remain material, unresolved and private. Retain their exact question dependencies; "
                "do not create another source gap or plan blocker solely for them. Draft supported identity and local purpose for every "
                "already selected actor without asserting encounter rank. Actual independent page-bound rank/source approval and explicit "
                "selection reconciliation remain required; this drafting context grants neither facts nor approval."}

    def permits_question(self, identity: tuple[str, str], question: Any) -> bool:
        return self.question_versions.get(identity) == digest(question.model_dump(mode="json"))

    def effective_blockers(self, effective: Any) -> tuple[str, ...]:
        # Keep the original effective dependencies intact for audit and final
        # acceptance. Only this transient drafting projection defers bound rank.
        return replace(effective, remaining_dependencies=tuple(row for row in effective.remaining_dependencies
            if row.owner == "boundary" or not self.permits_question((row.owner, row.question.key), row.question))).blockers


def provisional_rank_drafting(owner: Any, selection: Any) -> ProvisionalRankDrafting | None:
    """Reproduce rank-only readiness from the same sealed owner in current/cold paths."""
    from pipeline.research.guide_authoring import owner_question_maps
    from pipeline.research.guide_entries import finalize_selection, selection_coverage_gaps
    from pipeline.research.guide_owner_inputs import VerifiedGuideOwnerInputs

    if owner is None:
        return None
    if not isinstance(owner, VerifiedGuideOwnerInputs):
        raise ValueError("Provisional rank drafting requires verified owner inputs")
    owner.validate()
    if owner.selection != selection or owner.selection_proposal is None:
        raise ValueError("Provisional rank drafting changed its exact selected owner")
    cast = owner.entries.cast
    if selection.inventory_complete or cast is None or not cast.pending_rank_coverage:
        return None
    if (owner.basis.metadata.kind != "instance" or owner.basis.blockers or owner.entries.gaps or cast.gaps
            or {actor.id for actor in cast.inventory.actors} != {actor.id for actor in selection.characters}):
        return None
    coverage = [row for row in owner.selection_proposal.coverage if row.section == "characters"]
    if len(coverage) != 1:
        return None
    pending = validate_pending_selection_rank_obligations(coverage[0].provisional_obligations,
        cast=cast, questions=owner.selection_proposal.questions, require_current_rows=True)
    reproduced = finalize_selection(owner.selection_proposal, basis=owner.basis, entries=owner.entries, library=owner.library)
    if reproduced != selection:
        raise ValueError("Provisional rank drafting does not reproduce its exact selected owner")
    rank_keys = provisional_rank_question_keys(cast, owner.selection_proposal.questions)
    scoped_keys = set()
    if owner.entries.source_packet.get("roster_question_relevance") is not None:
        from pipeline.research.guide_question_dependencies import roster_relevance_question_keys

        # Owner sealing authenticates the source/independent receipt first;
        # this projection preserves its exact unresolved factual question.
        scoped_keys = roster_relevance_question_keys(owner.entries)
    if any(q.material and q.status != "resolved" and q.key not in rank_keys | scoped_keys
            for q in owner.selection_proposal.questions):
        return None
    allowed = {*selection_rank_obligation_gaps(pending), *selection_coverage_gaps(coverage)}
    if not pending or set(selection.inventory_gaps) != allowed:
        return None
    versions = {binding.question_key: binding.question_revision_sha256
        for row in cast.pending_rank_coverage for binding in row.question_bindings}
    _, current = owner_question_maps(owner.basis, owner)
    questions = {identity: digest(question.model_dump(mode="json")) for identity, question in current.items()
        if identity[0] != "boundary" and versions.get(question.key) == digest(question.model_dump(mode="json"))}
    if {identity[1] for identity in questions} != set(versions):
        raise ValueError("Provisional rank drafting lost an exact bound owner question")
    return ProvisionalRankDrafting(questions, digest(selection.model_dump(mode="json")),
        digest(cast.model_dump(mode="json")), tuple(pending))


def _state_digest(value: Any) -> str:
    # These two host dataclasses contain sets. Their semantic snapshot must not
    # depend on Python's set iteration order after a process restart.
    payload = TypeAdapter(type(value)).dump_python(value, mode="json")
    for key in ("offered_evidence_ids", "offered_documents"):
        payload[key] = sorted(payload[key])
    return digest(payload)


def rank_selection_bindings(
    *, parent_proposal: SelectionProposal, parent_selection: GuideSelection,
    original_proposal_payload: Mapping[str, Any],
    page: InstanceGuideV2, basis: GuideBasis, entries: GuideEntries,
    source_review: GuideSourceReview, review_packet: Mapping[str, Any],
    delivery: RankApprovalDelivery, library: SourceLibrary,
) -> RankSelectionBindings:
    """Snapshot verified inputs at request creation; do not regenerate on resume."""
    from pipeline.research.guide_authoring import _source_snapshot
    from pipeline.research.guide_entries import SelectionProposal

    delivery = RankApprovalDelivery.model_validate(delivery.model_dump(mode="json"))
    if entries.cast is None:
        raise ValueError("Rank reconciliation requires the exact independent cast")
    if SelectionProposal.model_validate(dict(original_proposal_payload)) != parent_proposal:
        raise ValueError("Original proposal payload does not describe the retained typed proposal")
    if digest(dict(review_packet)) != delivery.source_packet_sha256:
        raise ValueError("Rank approval delivery does not bind this exact review packet")
    records = review_packet.get("source_records", [])
    records = expand_source_records(records) if isinstance(records, dict) else records
    packet_ids = {row["evidence_id"] for row in records}
    if set(delivery.delivered_evidence_ids) - packet_ids:
        raise ValueError("Rank approval delivery claims evidence absent from its exact packet")
    if _source_snapshot(library, delivery.delivered_evidence_ids) != delivery.source_snapshot_sha256:
        raise ValueError("Rank approval originals changed after their admitted delivery")
    if {library.record(eid)["document_id"] for eid in delivery.delivered_evidence_ids} - set(delivery.delivered_document_ids):
        raise ValueError("Rank approval delivery lost an original document identity")
    return RankSelectionBindings(
        original_proposal_payload_sha256=digest(dict(original_proposal_payload)),
        parent_proposal_sha256=digest(parent_proposal.model_dump(mode="json")),
        parent_selection_sha256=digest(parent_selection.model_dump(mode="json")),
        page_sha256=digest(page.model_dump(mode="json")),
        cast_sha256=digest(entries.cast.model_dump(mode="json")),
        pending_rank_sha256=digest([item.model_dump(mode="json") for item in entries.cast.pending_rank_coverage]),
        questions_sha256=digest([item.model_dump(mode="json") for item in parent_proposal.questions]),
        basis_state_sha256=_state_digest(basis), entries_state_sha256=_state_digest(entries),
        source_review_sha256=digest(source_review.model_dump(mode="json")),
        review_delivery_sha256=digest(delivery.model_dump(mode="json")),
        source_reader_view_sha256=getattr(library, "view_digest", None),
        source_capture_view_sha256=getattr(library, "source_view_ref", None),
        source_document_registry_sha256=digest(library.documents),
    )


def _public_structure(selection: GuideSelection) -> dict[str, Any]:
    value = selection.model_dump(mode="json", exclude={"inventory_complete", "inventory_gaps"})
    for collection in ("characters", "landmarks", "story_invitations"):
        value[collection].sort(key=lambda item: item["id"])
    for item in value["characters"]:
        for portrait in (item["default_identity"], item["revealed_identity"]):
            if portrait is not None:
                portrait.pop("approved_names", None)  # Private alias catalog is not page metadata.
    return value


def reconcile_rank_coverage_selection(
    reconciliation: RankSelectionReconciliation, *, parent_proposal: SelectionProposal,
    original_proposal_payload: Mapping[str, Any],
    parent_selection: GuideSelection, page: InstanceGuideV2, basis: GuideBasis,
    entries: GuideEntries, source_review: GuideSourceReview, review_packet: Mapping[str, Any],
    delivery: RankApprovalDelivery, library: SourceLibrary,
) -> ReconciledRankSelection:
    """Re-finalize the whole successor; discharge only explicitly approved rows."""
    from pipeline.research.guide_authoring import selection_from_page
    from pipeline.research.guide_entries import SelectionProposal, finalize_selection

    reconciliation = RankSelectionReconciliation.model_validate(reconciliation.model_dump(mode="json"))
    current = rank_selection_bindings(parent_proposal=parent_proposal, parent_selection=parent_selection,
        original_proposal_payload=original_proposal_payload,
        page=page, basis=basis, entries=entries, source_review=source_review, review_packet=review_packet,
        delivery=delivery, library=library)
    if current != reconciliation.bindings:
        raise ValueError("Rank reconciliation does not bind these exact parent, source and approval records")
    cast = entries.cast
    assert cast is not None
    if basis.metadata.id != page.instance_id or cast.inventory.page_id != page.instance_id:
        raise ValueError("Rank reconciliation belongs to a different instance")
    if not cast.pending_rank_coverage:
        raise ValueError("Rank reconciliation has no genuine pending rank records")
    if finalize_selection(parent_proposal, basis=basis, entries=entries, library=library) != parent_selection:
        raise ValueError("Parent selection does not reproduce from its full original proposal")
    if _public_structure(selection_from_page(page)) != _public_structure(parent_selection):
        raise ValueError("Rank reconciliation cannot change original character, role, disclosure or public metadata")
    inventory_ids = {actor.id for actor in cast.inventory.actors}
    actor_ids = {actor.id for actor in cast.actors}
    if (inventory_ids != actor_ids or actor_ids != {actor.id for actor in page.characters}
            or len(actor_ids) != len(cast.actors)):
        raise ValueError("Rank reconciliation requires every independent mandatory/significant actor record")
    provisional_rank_question_keys(cast, parent_proposal.questions)
    pending = {item.row_key: item for item in cast.pending_rank_coverage}
    if {item.row_key for item in reconciliation.provisional_obligations} != set(pending):
        raise ValueError("Fresh rank reconciliation must account for every exact pending row")
    for obligation in reconciliation.provisional_obligations:
        item = pending[obligation.row_key]
        if (obligation.pending_sha256 != digest(item.model_dump(mode="json"))
                or obligation.question_bindings != item.question_bindings):
            raise ValueError("Rank obligation does not bind its exact pending row and question revisions")
    # Hash the retained payload member itself. A later model default must not
    # silently change the hash domain of a historical coverage record.
    coverage = next((item for item in original_proposal_payload["coverage"]
                     if item["section"] == "characters"), None)
    if coverage is None or digest(coverage) != reconciliation.parent_coverage_sha256:
        raise ValueError("Rank reconciliation lost its exact original section-coverage record")
    # The shared validator reports missing/rejected approvals as gap prose for
    # the whole cast. Check membership from its typed records instead, so an
    # unrequested approval cannot block or silently settle the requested row.
    rows = {row.proposal.key: row for row in cast.rows}
    inventory = {actor.id: actor for actor in cast.inventory.actors}
    for key, item in pending.items():
        row = rows.get(key)
        if (row is None or row.proposal.classification != "unresolved"
                or row.proposal.rank_only_coverage != item.proposal
                or row.actor_ids != item.actor_ids or key not in cast.required_roster_keys
                or any(actor_id not in actor_ids or inventory[actor_id].inclusion != "required"
                       for actor_id in item.actor_ids)):
            raise ValueError("Rank settlement lacks complete mandatory membership: " + key)
    # Authenticate every supplied decision (including unrequested rows) against
    # the full original cast/page, exact originals and actual review delivery.
    # Do not scope by matching or deleting the validator's human-readable gaps.
    validate_rank_coverage_decisions(cast, page, source_review.rank_coverage_decisions,
        library=library, offered_evidence_ids=delivery.delivered_evidence_ids,
        offered_documents=delivery.delivered_document_ids)
    approvals = {item.row_key: item for item in source_review.rank_coverage_decisions}
    for key in reconciliation.discharge_row_keys:
        approval = approvals.get(key)
        if approval is None or approval.disposition != "approve":
            raise ValueError("Requested rank-only settlement lacks an independent approval: " + key)
    obligations = [item.model_copy(update={"state": "discharged",
        "approval_sha256": digest(approvals[item.row_key].model_dump(mode="json"))})
        if item.row_key in reconciliation.discharge_row_keys else item.model_copy(deep=True)
        for item in reconciliation.provisional_obligations]
    raw = parent_proposal.model_dump(mode="json")
    for item in raw["coverage"]:
        if item["section"] == "characters":
            item["complete"] = True
            item["reason"] = reconciliation.successor_coverage_reason
    proposal = SelectionProposal.model_validate(raw)
    selection = finalize_selection(proposal, basis=basis, entries=entries, library=library)
    gaps = list(dict.fromkeys([*selection.inventory_gaps, *cast.gaps,
                              *selection_rank_obligation_gaps(obligations)]))
    selection = selection.model_copy(update={"inventory_complete": not gaps, "inventory_gaps": gaps})
    if _public_structure(selection) != _public_structure(parent_selection):
        raise ValueError("Rank reconciliation changed selected public structure")
    receipt = RankSelectionReceipt(
        reconciliation_sha256=digest(reconciliation.model_dump(mode="json")), parent_bindings=current,
        successor_proposal_sha256=digest(proposal.model_dump(mode="json")),
        successor_selection_sha256=digest(selection.model_dump(mode="json")),
        successor_obligations=obligations, preserved_page_sha256=current.page_sha256,
        preserved_cast_sha256=current.cast_sha256, preserved_questions_sha256=current.questions_sha256,
        remaining_gaps=gaps,
    )
    return ReconciledRankSelection(proposal, selection, receipt)


# V8 rank requirements are a host result. Old native warnings remain immutable.
class RankWarningDependencyRow(EditorialModel):
    warning_id: Text
    warning_sha256: SHA256
    disposition: Literal["rank_coverage_only", "mixed", "unbound"]
    requirement_ids: list[Text]
    evidence_ids: list[Text]
    reason: Text


class RankWarningDependencyProposal(EditorialModel):
    schema_version: Literal["rank_warning_dependency_proposal.v1"] = "rank_warning_dependency_proposal.v1"
    context_sha256: SHA256
    rows: list[RankWarningDependencyRow]


class RankWarningDependencyCheck(EditorialModel):
    warning_id: Text
    verdict: Literal["uphold", "not_upheld"]
    evidence_ids: list[Text]
    reason: Text


class RankWarningDependencyAssessment(EditorialModel):
    schema_version: Literal["rank_warning_dependency_assessment.v1"] = "rank_warning_dependency_assessment.v1"
    context_sha256: SHA256
    proposal_sha256: SHA256
    rows: list[RankWarningDependencyCheck]


class RankWarningDependencyReceipt(EditorialModel):
    schema_version: Literal["rank_warning_dependency_receipt.v1"] = "rank_warning_dependency_receipt.v1"
    context_sha256: SHA256
    owner_producer: GuideArtifactBinding
    independent_producer: GuideArtifactBinding
    proposal_sha256: SHA256
    assessment_sha256: SHA256
    satisfied_warning_ids: list[Text]


class HostRankCoverageReturnDerivation(EditorialModel):
    schema_version: Literal["host_rank_coverage_return.v1"] = "host_rank_coverage_return.v1"
    producer_kind: Literal["host_component_rank_return"] = "host_component_rank_return"
    authority: GuideArtifactBinding
    scope_sha256: SHA256
    reconciliation: RankSelectionReconciliation
    rank_receipt: RankSelectionReceipt
    payload: dict[str, Any]
    selection: dict[str, Any]
    context_sha256: SHA256
    warning_dependencies: RankWarningDependencyReceipt | None
    raw_draft_sha256: SHA256
    satisfied_plan_dependencies: list[SHA256]
    satisfied_warning_indices: dict[str, SHA256]
    publication_approved: Literal[False] = False


@dataclass(frozen=True)
class RankReturnInputs:
    inputs: Any
    scope: Any
    authority: GuideArtifactBinding
    reconciliation: RankSelectionReconciliation
    result: ReconciledRankSelection
    packet_context: Mapping[str, Any]
    records: Mapping[str, Any]
    plan_dependencies: tuple[Any, ...]
    warning_indices: Mapping[str, int]


_RANK_REQUIREMENT_CAPABILITY = object()
_RANK_WARNING_PAIR_CAPABILITY = object()


@dataclass(frozen=True)
class _QualifiedRankWarningPair:
    context_sha256: str
    receipt_sha256: str
    satisfied_warning_ids: tuple[str, ...]
    _capability: object


@dataclass(frozen=True)
class QualifiedRankRequirements:
    """Current/cold factory output; a serialized result cannot grant this effect."""
    original_raw_draft_sha256: str
    plan_proposal_sha256: str
    successor_selection_sha256: str
    plan_dependency_hashes: frozenset[str]
    original_questions: Mapping[tuple[str, str], str]
    satisfied_warning_indices: Mapping[int, str]
    context: RankReturnInputs
    _capability: object
    _snapshot_sha256: str

    def _snapshot(self) -> str:
        return digest({"raw": self.original_raw_draft_sha256, "plan": self.plan_proposal_sha256,
            "selection": self.successor_selection_sha256, "dependencies": sorted(self.plan_dependency_hashes),
            "questions": [[*key, value] for key, value in sorted(self.original_questions.items())],
            "warnings": dict(self.satisfied_warning_indices), "context": self.context.packet_context})

    def validate(self) -> None:
        if self._capability is not _RANK_REQUIREMENT_CAPABILITY or self._snapshot_sha256 != self._snapshot():
            raise ValueError("Rank requirement effect lacks qualified native authority or changed")
        current = _rank_selection_derivation(self.context.reconciliation, **_rank_return_context(self.context.inputs))
        if current.receipt != self.context.result.receipt:
            raise ValueError("Rank requirement approval or source context changed")
        self.context.inputs.protected_authoring.validate(library=self.context.inputs.library)

    def permits_dependency(self, dependency: Any, original: Any, current: Any) -> bool:
        self.validate()
        ref = dependency.question_ref
        identity = (ref.owner, ref.key)
        expected = self.original_questions.get(identity)
        return (digest(dependency.model_dump(mode="json")) in self.plan_dependency_hashes
            and expected is not None and digest(original.model_dump(mode="json")) == expected
            and digest(current.model_dump(mode="json")) == expected)

    def validate_plan(self, proposal: Any, selection: Any) -> None:
        self.validate()
        if (digest(proposal.model_dump(mode="json")) != self.plan_proposal_sha256
                or digest(selection.model_dump(mode="json")) != self.successor_selection_sha256):
            raise ValueError("Rank requirement effect changed its retained plan or selection")

    def validate_draft(self, draft: Any, selection: Any) -> None:
        self.validate()
        if (digest(draft.model_dump(mode="json")) != self.original_raw_draft_sha256
                or digest(selection.model_dump(mode="json")) != self.successor_selection_sha256):
            raise ValueError("Rank requirement effect changed its immutable raw manuscript")

    def plan_arguments(self) -> dict[str, Any]:
        """Reuse the qualified original public meanings, not a newly accepted pair."""
        from pipeline.research.guide_authoring import PlanProposalV2, owner_question_maps
        from pipeline.research.guide_owner_inputs import qualified_loaded_planning_inputs
        from pipeline.research.guide_public_selection_io import qualify_public_selection
        from pipeline.research.guide_question_dependencies import (
            accepted_roster_question_assessments,
        )
        from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

        self.validate()
        inputs = self.context.inputs
        if not isinstance(inputs.protected_authoring.plan_proposal, PlanProposalV2):
            return {}
        planning = qualified_loaded_planning_inputs(inputs)
        owner = inputs.owner_inputs
        basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
            library=inputs.library, offered_evidence_ids=owner.authorized_original_ids,
            entries=owner.entries, selection=owner.selection)
        if planning.public_selection_receipt is None:
            raise ValueError("Rank metadata return lacks its actual original checked public meanings")
        public = qualify_public_selection(planning.public_selection_receipt, owner=owner, basis=basis,
            selection=owner.selection, library=inputs.library, roots=inputs.artifact_roots,
            native_origins=owner.provenance.native_origins)
        origin, current = owner_question_maps(basis, owner)
        return {"effective_public_obligations": public.effective, "origin_questions": origin,
            "current_questions": current, "accepted_question_assessments": accepted_roster_question_assessments(owner)}

    def permits_warning(self, index: int, warning: Any) -> bool:
        self.validate()
        return self.satisfied_warning_indices.get(index) == digest(warning.model_dump(mode="json"))


@dataclass(frozen=True)
class RankCoverageReturnResult:
    entries: Any
    selection: Any
    receipt: HostRankCoverageReturnDerivation
    ready: bool  # Scoped requirements only; never whole-guide approval.
    proposal: Any
    rank_discharge: HostRankDischarge
    requirement_effects: QualifiedRankRequirements


def _rank_return_context(inputs: Any) -> dict[str, Any]:
    if (inputs.selection_proposal is None or inputs.original_selection_payload is None
            or inputs.selection is None or inputs.prepared_draft is None
            or not isinstance(inputs.prepared_draft.page, InstanceGuideV2)
            or inputs.source_review is None or inputs.review_packet is None or inputs.rank_delivery is None):
        raise ValueError("Rank component return lacks exact source/selection/review inputs")
    return dict(parent_proposal=inputs.selection_proposal, parent_selection=inputs.selection,
        original_proposal_payload=inputs.original_selection_payload, page=inputs.prepared_draft.page,
        basis=inputs.basis, entries=inputs.entries, source_review=inputs.source_review,
        review_packet=inputs.review_packet, delivery=inputs.rank_delivery, library=inputs.library)


def _rank_warning_records(inputs: Any, context: Mapping[str, Any]) -> dict[str, Any]:
    from pipeline.research.guide_delivery import (
        merge_original_records,
        packet_original_records,
        validate_original_records,
    )
    from pipeline.research.packets import referenced_evidence

    records = merge_original_records(inputs.owner_inputs.source_records,
        packet_original_records(inputs.review_packet), packet_original_records(inputs.protected_authoring.bound_prose.source_packet))
    required = referenced_evidence(context)
    if required - records.keys():
        raise ValueError("Rank warning input lacks already qualified original proof")
    selected = {key: records[key] for key in sorted(required)}
    validate_original_records(inputs.library, selected)
    return selected


def validate_rank_coverage_return_scope(inputs: Any, scope: Any, *,
        authority_binding: GuideArtifactBinding) -> RankReturnInputs:
    """Qualify immutable old inputs; this alone grants no warning disposition."""
    from pipeline.research.guide_authoring import owner_question_maps
    from pipeline.research.guide_body import PreparedBody
    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_owner_inputs import (
        VerifiedGuideOwnerInputs,
        VerifiedProtectedAuthoringInputs,
    )

    owner, protected = inputs.owner_inputs, inputs.protected_authoring
    if not isinstance(owner, VerifiedGuideOwnerInputs) or not isinstance(protected, VerifiedProtectedAuthoringInputs):
        raise ValueError("Rank component return requires qualified owner and protected authoring")
    owner.validate()
    protected.validate(library=inputs.library)
    if owner.selection != inputs.selection or protected.prepared_draft.page != inputs.prepared_draft.page:
        raise ValueError("Rank component return changed its protected current page")
    roots = inputs.artifact_roots
    expected = {"entries": inputs.entries, "selection_proposal": inputs.selection_proposal,
        "selection": inputs.selection, "prepared_draft": inputs.prepared_draft, "prepared_plan": protected.prepared_plan}
    for name, model in expected.items():
        value = verify_artifact_binding(getattr(scope, name), roots).value
        # Entries are a dataclass; their ordinary importer already verifies the
        # exact manifested entries reference in the sealed producer record.
        if name in {"entries", "selection_proposal"}:
            if owner.provenance is None or getattr(owner.provenance.producers, name) != getattr(scope, name):
                raise ValueError("Rank component scope changed the exact " + name + " producer")
        elif value != model.model_dump(mode="json"):
            raise ValueError("Rank component scope changed its exact " + name)
    cast = inputs.entries.cast
    if cast is None:
        raise ValueError("Rank component return requires pending independent cast")
    pending = {row.row_key: row for row in cast.pending_rank_coverage}
    if not scope.pending_revisions or any(key not in pending or digest(pending[key].model_dump(mode="json")) != version
            for key, version in scope.pending_revisions.items()):
        raise ValueError("Rank component scope changed its exact pending rows")
    approvals = {row.row_key: row for row in inputs.source_review.rank_coverage_decisions}
    # Decisions live in their actual source-review artifact, not invented row files.
    review_values = [verify_artifact_binding(ref, roots).value for ref in scope.rank_decisions]
    actual_review = inputs.source_review.model_dump(mode="json")
    if (any(value.get("payload", value) != actual_review for value in review_values)
            or set(scope.pending_revisions) - set(approvals)):
        raise ValueError("Rank component scope lacks the exact actual source approval records")
    context = _rank_return_context(inputs)
    coverage = next(row for row in inputs.original_selection_payload["coverage"] if row["section"] == "characters")
    reconciliation = RankSelectionReconciliation(bindings=rank_selection_bindings(**context),
        parent_coverage_sha256=digest(coverage), factual_membership_complete=True,
        provisional_obligations=pending_selection_rank_obligations(cast, inputs.selection_proposal.questions),
        discharge_row_keys=sorted(scope.pending_revisions),
        successor_coverage_reason="Exact current independent approvals satisfy the scoped rank-coverage requirements; rank facts remain unknown.")
    result = _rank_selection_derivation(reconciliation, **context)
    body = PreparedBody.model_validate(verify_artifact_binding(scope.body, roots).value)
    component_producer = getattr(getattr(inputs, "authoring_artifacts", None), "producer", None)
    if getattr(component_producer, "prepared_body", None) != scope.body:
        raise ValueError("Rank warning return lacks its exact declared body component")
    raw = protected.raw_draft
    if (body.result.page.model_dump(mode="json") != {key: value for key, value in raw.page.model_dump(mode="json").items() if key != "at_a_glance"}
            or raw.writer_gaps[:len(body.result.writer_gaps)] != body.result.writer_gaps):
        raise ValueError("Rank warning scope changed retained body or its original warnings")
    body_warnings = body.result.writer_gaps
    if len({row.key for row in body_warnings}) != len(body_warnings):
        raise ValueError("Rank warning scope has ambiguous original warning keys")
    actual_warnings = {row.key: digest(row.model_dump(mode="json")) for row in body_warnings}
    if any(actual_warnings.get(key) != version for key, version in scope.warning_revisions.items()):
        raise ValueError("Rank warning scope changed its exact original warning")
    origins, questions = owner_question_maps(inputs.basis, owner)
    plan_dependencies = tuple(protected.prepared_plan.question_dependencies) if hasattr(protected.prepared_plan, "question_dependencies") else ()
    plan_refs = {(row.question_ref.owner, row.question_ref.key): row.question_ref for row in plan_dependencies}
    required_refs = {("entries", binding.question_key): binding.question_revision_sha256
        for row in pending.values() for binding in row.question_bindings}
    complete_bridge = all(identity in plan_refs and plan_refs[identity].question_sha256 == version
        and identity in questions and digest(questions[identity].model_dump(mode="json")) == version
        for identity, version in required_refs.items())
    # The full host-computed set includes every row bound to these typed refs,
    # including unrequested/unapproved rows. It can never be an approved subset.
    requirements = [{"id": "rank-" + digest(row.model_dump(mode="json"))[:24],
        "pending": row.model_dump(mode="json"), "pending_sha256": digest(row.model_dump(mode="json")),
        "approval": approvals[row.row_key].model_dump(mode="json") if row.row_key in approvals else None}
        for row in cast.pending_rank_coverage]
    targets, indices = [], {}
    if scope.warning_dependencies is not None:
        if not complete_bridge:
            raise ValueError("Legacy warning binding lacks the full original typed plan/question bridge")
        for target in scope.warning_dependencies.targets:
            if (target.body_producer != getattr(component_producer, "body_phase", None)
                    or target.body_payload_sha256 != digest(body.result.model_dump(mode="json"))
                    or target.body_producer.path != body.producer.artifact_path
                    or target.gap_index >= len(body_warnings)):
                raise ValueError("Rank dependency target changed its actual body producer or warning index")
            gap = body_warnings[target.gap_index]
            if (target.key != gap.key or target.field_path != gap.field_path
                    or target.gap_sha256 != digest(gap.model_dump(mode="json"))
                    or scope.warning_revisions.get(target.key) != target.gap_sha256):
                raise ValueError("Rank dependency target changed its exact native warning")
            native = verify_artifact_binding(target.body_producer, roots).value
            if native.get("payload") != body.result.model_dump(mode="json"):
                raise ValueError("Rank warning target does not belong to its original native body")
            warning_id = "warning-" + digest(target.model_dump(mode="json"))[:24]
            targets.append({"id": warning_id, "target": target.model_dump(mode="json"), "warning": gap.model_dump(mode="json")})
            indices[warning_id] = target.gap_index
    packet = {"schema_version": "rank_warning_dependency_context.v1", "page_id": inputs.selection.page_id,
        "authority": authority_binding.model_dump(mode="json"), "scope_sha256": digest(scope.model_dump(mode="json")),
        "rank_bindings": reconciliation.bindings.model_dump(mode="json"), "targets": targets,
        "requirements": requirements, "typed_plan_dependencies": [row.model_dump(mode="json") for row in plan_dependencies],
        "current_questions": [{"owner": key[0], "question": value.model_dump(mode="json")}
            for key, value in sorted(questions.items())],
        "original_questions": [{"owner": key[0], "question": value.model_dump(mode="json")}
            for key, value in sorted(origins.items())],
        "current_roles": [{"id": actor.id, "roles": [row.model_dump(mode="json") for row in actor.proposal.roles],
            "no_badge_reason": actor.proposal.no_badge_reason,
            "no_badge_evidence_ids": list(actor.proposal.no_badge_evidence_ids),
            "disclosure": actor.proposal.disclosure.model_dump(mode="json")} for actor in cast.actors],
        "all_old_warnings": [row.model_dump(mode="json") for row in raw.writer_gaps],
        "current_material_gaps": {"basis": list(inputs.basis.blockers), "entries": list(inputs.entries.gaps),
            "cast": list(cast.gaps), "selection": list(inputs.selection.inventory_gaps),
            "plan": list(protected.prepared_plan.gaps)},
        "raw_draft_sha256": digest(raw.model_dump(mode="json")),
        "plan_proposal_sha256": digest(protected.plan_proposal.model_dump(mode="json"))}
    records = _rank_warning_records(inputs, packet) if targets else {}
    return RankReturnInputs(inputs, scope, authority_binding, reconciliation, result, packet, records,
        tuple(row for row in plan_dependencies if (row.question_ref.owner, row.question_ref.key) in required_refs), indices)


def _validate_warning_proposal(proposal: RankWarningDependencyProposal, context: RankReturnInputs,
        offered: Collection[str]) -> None:
    if proposal.context_sha256 != digest(context.packet_context):
        raise ValueError("Rank warning proposal changed its exact current context")
    targets = {row["id"]: row for row in context.packet_context["targets"]}
    if len({row.warning_id for row in proposal.rows}) != len(proposal.rows) or {row.warning_id for row in proposal.rows} != set(targets):
        raise ValueError("Rank warning proposal must cover each exact target once")
    required = {row["id"] for row in context.packet_context["requirements"]}
    for row in proposal.rows:
        if row.warning_sha256 != targets[row.warning_id]["target"]["gap_sha256"]:
            raise ValueError("Rank warning proposal changed its raw warning hash")
        if len(set(row.requirement_ids)) != len(row.requirement_ids) or set(row.evidence_ids) - set(offered):
            raise ValueError("Rank warning proposal invents a requirement or unread proof")
        if row.disposition == "rank_coverage_only":
            if set(row.requirement_ids) != required or not required or not row.evidence_ids:
                raise ValueError("Exclusive warning binding requires the full exact rank requirement set")
        elif row.requirement_ids:
            raise ValueError("Mixed/unbound warning must retain its whole unresolved effect")


def _validate_warning_assessment(assessment: RankWarningDependencyAssessment,
        proposal: RankWarningDependencyProposal, context: RankReturnInputs, offered: Collection[str]) -> None:
    if (assessment.context_sha256 != digest(context.packet_context)
            or assessment.proposal_sha256 != digest(proposal.model_dump(mode="json"))
            or len({row.warning_id for row in assessment.rows}) != len(assessment.rows)
            or {row.warning_id for row in assessment.rows} != {row.warning_id for row in proposal.rows}):
        raise ValueError("Rank warning independent assessment changed its exact proposal/targets")
    for row in assessment.rows:
        if set(row.evidence_ids) - set(offered):
            raise ValueError("Rank warning assessment cites proof absent from its actual delivery")
        proposed = next(item for item in proposal.rows if item.warning_id == row.warning_id)
        if row.verdict == "uphold" and proposed.disposition == "rank_coverage_only" and not row.evidence_ids:
            raise ValueError("Exclusive independent warning judgment needs original proof")



def _rank_warning_packet(context: RankReturnInputs,
        proposal: RankWarningDependencyProposal | None = None) -> dict[str, Any]:
    packet = {"subject": {"id": context.inputs.selection.page_id},
        "rank_warning_dependency_context": deepcopy(dict(context.packet_context)),
        "context_sha256": digest(context.packet_context),
        "source_records": [deepcopy(context.records[key]) for key in sorted(context.records)]}
    if proposal is not None:
        packet.update(proposal=proposal.model_dump(mode="json"),
            proposal_sha256=digest(proposal.model_dump(mode="json")))
    return packet


def _qualify_rank_warning_phase(reference: GuideArtifactBinding, context: RankReturnInputs, *,
        roots: Mapping[str, Any], model: Any, role: str, terminal: str,
        proposal: RankWarningDependencyProposal | None = None) -> tuple[Any, Any]:
    from pipeline.research.guide_correction_contracts import verify_artifact_binding
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import phase_original_records, validate_original_records
    from pipeline.research.guide_owner_inputs import authenticated_native_action

    root = _Root(reference.root_id, roots[reference.root_id])
    if root.read(reference.path, manifested=True)[1] != reference:
        raise ValueError("Rank warning producer binding changed")
    origin_id = context.inputs.owner_inputs.provenance.native_origins.get(reference.root_id, reference.root_id)
    origin = root if origin_id == reference.root_id else _Root(origin_id, roots[origin_id])
    phase = _completed_phase(root, reference.path, origin=origin if origin is not root else None)
    operation = phase.artifact["header"]["model_operation_id"]
    action, _ = authenticated_native_action(origin, operation, phase.artifact["history"])
    request = origin.read(f"model-operations/{operation}/codex-request.json")[0]
    if (phase.artifact["header"]["schema_version"] != model.__name__ + ".v1"
            or request.get("role") != role or action.get("name") != terminal
            or action.get("arguments") != phase.artifact["payload"]
            or phase.artifact["header"]["subject_id"] != context.inputs.selection.page_id):
        raise ValueError("Rank warning judgment changed actual native role, action or page")
    expected = _rank_warning_packet(context, proposal)
    if any(phase.packet.get(key) != value for key, value in expected.items() if key != "source_records"):
        raise ValueError("Rank warning native judgment changed its exact context/proposal")
    records = phase_original_records(phase)
    validate_original_records(context.inputs.library, records)
    if set(records) != set(context.records):
        raise ValueError("Rank warning judgment did not receive every exact original")
    # Both old and new handle formats use the ordinary literal-record validator.
    for key in records:
        if {k: v for k, v in records[key].items() if k != "pointer"} != {
                k: v for k, v in context.records[key].items() if k != "pointer"}:
            raise ValueError("Rank warning original delivery differs from its current input")
    verify_artifact_binding(context.authority, roots)
    return model.model_validate(phase.artifact["payload"]), phase


def _rank_warning_pair(receipt: RankWarningDependencyReceipt, context: RankReturnInputs, *,
        roots: Mapping[str, Any]) -> _QualifiedRankWarningPair:
    from datetime import datetime

    page = context.inputs.selection.page_id
    proposal, owner = _qualify_rank_warning_phase(receipt.owner_producer, context, roots=roots,
        model=RankWarningDependencyProposal, role=page + "-writer",
        terminal="submit_rank_warning_dependency_proposal")
    _validate_warning_proposal(proposal, context, context.records)
    assessment, independent = _qualify_rank_warning_phase(receipt.independent_producer, context, roots=roots,
        model=RankWarningDependencyAssessment, role=page + "-review",
        terminal="submit_rank_warning_dependency_assessment", proposal=proposal)
    _validate_warning_assessment(assessment, proposal, context, context.records)
    owner_header, independent_header = owner.artifact["header"], independent.artifact["header"]
    if (owner_header["model_operation_id"] == independent_header["model_operation_id"]
            or datetime.fromisoformat(independent_header["created_at"]) <= datetime.fromisoformat(owner_header["created_at"])):
        raise ValueError("Rank warning assessment must be a distinct later native operation")
    if (receipt.context_sha256 != digest(context.packet_context)
            or receipt.proposal_sha256 != digest(proposal.model_dump(mode="json"))
            or receipt.assessment_sha256 != digest(assessment.model_dump(mode="json"))):
        raise ValueError("Rank warning receipt changed its authenticated pair")
    all_approved = all(row.state == "discharged" for row in context.result.receipt.successor_obligations)
    checks = {row.warning_id: row for row in assessment.rows}
    satisfied = sorted(row.warning_id for row in proposal.rows
        if row.disposition == "rank_coverage_only" and checks[row.warning_id].verdict == "uphold" and all_approved)
    if receipt.satisfied_warning_ids != satisfied:
        raise ValueError("Rank warning receipt does not reproduce its exact requirement effect")
    return _QualifiedRankWarningPair(digest(context.packet_context), digest(receipt.model_dump(mode="json")),
        tuple(satisfied), _RANK_WARNING_PAIR_CAPABILITY)


def _rank_requirement_result(context: RankReturnInputs,
        warning_receipt: RankWarningDependencyReceipt | None, *,
        qualified_pair: _QualifiedRankWarningPair | None = None) -> RankCoverageReturnResult:
    if context.warning_indices and (not isinstance(qualified_pair, _QualifiedRankWarningPair)
            or qualified_pair._capability is not _RANK_WARNING_PAIR_CAPABILITY
            or warning_receipt is None or qualified_pair.context_sha256 != digest(context.packet_context)
            or qualified_pair.receipt_sha256 != digest(warning_receipt.model_dump(mode="json"))
            or list(qualified_pair.satisfied_warning_ids) != warning_receipt.satisfied_warning_ids):
        raise ValueError("Rank warning effect requires the actual authenticated native owner/check pair")
    discharged = {row.row_key for row in context.result.receipt.successor_obligations if row.state == "discharged"}
    pending = context.inputs.entries.cast.pending_rank_coverage
    dependencies = []
    questions = {}
    for dependency in context.plan_dependencies:
        ref = dependency.question_ref
        relevant = [row for row in pending if any(binding.question_key == ref.key
            and binding.question_revision_sha256 == ref.question_sha256 for binding in row.question_bindings)]
        if relevant and all(row.row_key in discharged for row in relevant):
            dependencies.append(digest(dependency.model_dump(mode="json")))
            questions[(ref.owner, ref.key)] = ref.question_sha256
    satisfied = warning_receipt.satisfied_warning_ids if warning_receipt else []
    warnings = {context.warning_indices[key]: next(row["target"]["gap_sha256"]
        for row in context.packet_context["targets"] if row["id"] == key) for key in satisfied}
    effects = QualifiedRankRequirements(context.packet_context["raw_draft_sha256"],
        context.packet_context["plan_proposal_sha256"], digest(context.result.selection.model_dump(mode="json")),
        frozenset(dependencies), questions, warnings, context, _RANK_REQUIREMENT_CAPABILITY, "")
    effects = replace(effects, _snapshot_sha256=effects._snapshot())
    derivation = HostRankCoverageReturnDerivation(authority=context.authority,
        scope_sha256=digest(context.scope.model_dump(mode="json")), reconciliation=context.reconciliation,
        rank_receipt=context.result.receipt, payload=context.result.proposal.model_dump(mode="json"),
        selection=context.result.selection.model_dump(mode="json"), context_sha256=digest(context.packet_context),
        warning_dependencies=warning_receipt, raw_draft_sha256=effects.original_raw_draft_sha256,
        satisfied_plan_dependencies=sorted(dependencies),
        satisfied_warning_indices={str(index): version for index, version in warnings.items()})
    ready = (set(context.scope.pending_revisions) <= discharged
        and (not context.warning_indices or set(satisfied) == set(context.warning_indices)))
    discharge = qualify_host_rank_discharge(context.reconciliation, **_rank_return_context(context.inputs))
    return RankCoverageReturnResult(context.inputs.entries, context.result.selection, derivation,
        ready, context.result.proposal, discharge, effects)


def _validate_rank_return_authority(inputs: Any, scope: Any, authority_binding: GuideArtifactBinding,
        roots: Mapping[str, Any]) -> None:
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV8,
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.runtime import canonical_bytes

    transaction = _Root(authority_binding.root_id, roots[authority_binding.root_id])
    request_raw, actual_authority = transaction.read(authority_binding.path, manifested=True)
    request = parse_correction_request_json(canonical_bytes(request_raw))
    if (authority_binding != actual_authority or authority_binding.path != "correction/request.json"
            or not isinstance(request, GuideCorrectionRequestV8) or request.work_scope != scope
            or request.page_id != inputs.selection.page_id
            or transaction.manifest["frozen"].get("guide_correction_lineage", {}).get("request_sha256")
                != digest(request.model_dump(mode="json"))):
        raise ValueError("Rank component return lacks its exact admitted current work scope")


def qualify_rank_coverage_return(inputs: Any, scope: Any, *, receipt: Any,
        roots: Mapping[str, Any], library: SourceLibrary,
        authority_binding: GuideArtifactBinding) -> RankCoverageReturnResult:
    """Cold/current factory: replay actual pair and domain rules, never trust flags."""
    if library is not inputs.library:
        raise ValueError("Rank component return changed its qualified source library")
    retained = HostRankCoverageReturnDerivation.model_validate(receipt)
    _validate_rank_return_authority(inputs, scope, authority_binding, roots)
    context = validate_rank_coverage_return_scope(inputs, scope, authority_binding=authority_binding)
    qualified_pair = None
    if retained.warning_dependencies is not None:
        if scope.warning_dependencies is None:
            raise ValueError("Rank return has no warning-binding authority")
        qualified_pair = _rank_warning_pair(retained.warning_dependencies, context, roots=roots)
    elif context.warning_indices:
        raise ValueError("Rank return is missing its actual warning-owner pair")
    result = _rank_requirement_result(context, retained.warning_dependencies, qualified_pair=qualified_pair)
    if result.receipt != retained:
        raise ValueError("Rank component result differs from exact current/cold derivation")
    return result


def run_rank_coverage_return(run: Any, inputs: Any, scope: Any, *,
        authority_binding: GuideArtifactBinding) -> RankCoverageReturnResult:
    """Two bounded private judgments only when explicit legacy-warning scope exists."""
    from pipeline.research.guide_owner_inputs import _current_root, owner_producer_binding

    root = _current_root(run)
    roots = {**inputs.artifact_roots, root.root_id: root.path}
    _validate_rank_return_authority(inputs, scope, authority_binding, roots)
    context = validate_rank_coverage_return_scope(inputs, scope, authority_binding=authority_binding)
    receipt = None
    if context.warning_indices:
        packet = _rank_warning_packet(context)
        owner = run.phase(inputs.selection.page_id, "component-rank-warning-owner", inputs.selection.page_id + "-writer",
            RankWarningDependencyProposal,
            "Bind only the exact old private warning to current rank-COVERAGE requirements. These are coverage approvals, "
            "not answered rank or role facts. Inspect ALL old warning text, current questions, roles and material gaps. "
            "Use rank_coverage_only only when the warning depends exclusively on the FULL supplied requirement ID set. "
            "Return mixed if another concern remains, unbound if the relationship is unsupported. Do not infer from matching "
            "keys, evidence counts or actor counts. Never edit prose, warning materiality, questions, badges or facts. "
            "Mixed/unbound is a valid settled outcome; no replacement prose or third retry is requested.",
            packet, terminal="submit_rank_warning_dependency_proposal", max_turns=1, source_tools=False,
            semantic_validator=lambda value, ids: _validate_warning_proposal(value, context, ids))
        proposal = RankWarningDependencyProposal.model_validate(owner.payload.model_dump(mode="json"))
        independent = run.phase(inputs.selection.page_id, "component-rank-warning-independent", inputs.selection.page_id + "-review",
            RankWarningDependencyAssessment,
            "Independently assess this exact private dependency proposal using the same original warning, typed questions, "
            "roles, every material gap and actual rank approvals. Uphold only an exact supported binding. A mixed role/source "
            "concern cannot disappear because actors are present or rank coverage passed. Judge no new world fact or prose. "
            "not_upheld and mixed/unbound are valid settled blocking outcomes, never instructions to retry toward acceptance.",
            _rank_warning_packet(context, proposal), terminal="submit_rank_warning_dependency_assessment",
            max_turns=1, source_tools=False,
            semantic_validator=lambda value, ids: _validate_warning_assessment(value, proposal, context, ids))
        assessment = RankWarningDependencyAssessment.model_validate(independent.payload.model_dump(mode="json"))
        if owner.artifact_path is None or independent.artifact_path is None:
            raise ValueError("Rank warning pair requires actual saved native producers")
        approved = all(row.state == "discharged" for row in context.result.receipt.successor_obligations)
        checks = {row.warning_id: row for row in assessment.rows}
        satisfied = sorted(row.warning_id for row in proposal.rows if row.disposition == "rank_coverage_only"
            and checks[row.warning_id].verdict == "uphold" and approved)
        receipt = RankWarningDependencyReceipt(context_sha256=digest(context.packet_context),
            owner_producer=owner_producer_binding(run, owner.artifact_path),
            independent_producer=owner_producer_binding(run, independent.artifact_path),
            proposal_sha256=digest(proposal.model_dump(mode="json")),
            assessment_sha256=digest(assessment.model_dump(mode="json")), satisfied_warning_ids=satisfied)
    qualified_pair = _rank_warning_pair(receipt, context, roots=roots) if receipt is not None else None
    candidate = _rank_requirement_result(context, receipt, qualified_pair=qualified_pair)
    return qualify_rank_coverage_return(inputs, scope, receipt=candidate.receipt,
        roots=roots, library=inputs.library, authority_binding=authority_binding)


class RankHostCompletionReceipt(EditorialModel):
    schema_version: Literal["rank_host_completion.v1"] = "rank_host_completion.v1"
    native_derivation: GuideArtifactBinding
    native_authority: GuideArtifactBinding
    host_authority: GuideArtifactBinding
    derivation_sha256: SHA256


def qualify_retained_rank_completion(inputs: Any, transition: Any, *,
        roots: Mapping[str, Any], library: SourceLibrary) -> RankCoverageReturnResult:
    """Reproduce a settled old pair under its original authority, without dispatch."""
    from pipeline.research.guide_correction_contracts import (
        ComponentFinishAcceptedRank,
        GuideCorrectionRequestV8,
        parse_correction_request_json,
        verify_artifact_binding,
    )
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.runtime import canonical_bytes

    if not isinstance(transition, ComponentFinishAcceptedRank):
        raise ValueError("Retained rank completion requires its exact typed pair proof")
    attempt = _Root(transition.prior_attempt_manifest.root_id, roots[transition.prior_attempt_manifest.root_id])
    if attempt.manifest_binding != transition.prior_attempt_manifest:
        raise ValueError("Retained rank completion changed its old attempt manifest")
    expected_authority = attempt.read("correction/request.json", manifested=True)[1]
    pair = transition.rank_pair
    if (transition.native_authority != expected_authority
            or pair.derivation != attempt.read("correction/rank-selection-derivation.json", manifested=True)[1]):
        raise ValueError("Retained rank completion changed its actual authority or derivation")
    old = parse_correction_request_json(canonical_bytes(verify_artifact_binding(expected_authority, roots).value))
    if (not isinstance(old, GuideCorrectionRequestV8) or old.kind != "rank_coverage_return"
            or digest(old.model_dump(mode="json")) != transition.prior_request_sha256):
        raise ValueError("Retained rank completion changed its original request")
    raw = verify_artifact_binding(pair.derivation, roots).value
    result = qualify_rank_coverage_return(inputs, old.work_scope, receipt=raw,
        roots=roots, library=library, authority_binding=expected_authority)
    actual = result.receipt.warning_dependencies
    if (actual is None or actual.owner_producer != pair.owner_producer
            or actual.independent_producer != pair.independent_producer
            or any(ref.root_id != attempt.root_id for ref in (pair.owner_producer, pair.independent_producer))):
        raise ValueError("Retained rank completion changed its actual settled pair")
    return result


def qualify_rank_host_completion_link(inputs: Any, *, binding: GuideArtifactBinding,
        roots: Mapping[str, Any], library: SourceLibrary) -> RankCoverageReturnResult:
    """Cold/current host link: retain old native authority and authenticate new permission."""
    from pipeline.research.guide_correction_contracts import (
        ComponentFinishAcceptedRank,
        ComponentWorkAuthorization,
        GuideCorrectionRequestV8,
        component_work_identity,
        parse_correction_request_json,
        verify_artifact_binding,
    )
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.runtime import canonical_bytes

    link = RankHostCompletionReceipt.model_validate(verify_artifact_binding(binding, roots).value)
    root = _Root(binding.root_id, roots[binding.root_id])
    if (binding.path != "correction/rank-host-completion.json"
            or link.host_authority != root.read("correction/request.json", manifested=True)[1]):
        raise ValueError("Rank host completion lacks its exact current manifested authority")
    host = parse_correction_request_json(canonical_bytes(verify_artifact_binding(link.host_authority, roots).value))
    auth_value, auth_ref = root.read("correction/component-work-authority.json", manifested=True)
    auth = ComponentWorkAuthorization.model_validate(auth_value)
    transition = auth.transition
    frozen = root.manifest["frozen"]
    claim = frozen.get("guide_component_work", {})
    if (not isinstance(host, GuideCorrectionRequestV8) or not isinstance(transition, ComponentFinishAcceptedRank)
            or auth_ref.raw_sha256 != host.work_authorization.raw_sha256
            or claim.get("authority_raw_sha256") != auth_ref.raw_sha256
            or claim.get("request_sha256") != digest(host.model_dump(mode="json"))
            or frozen.get("guide_correction_lineage", {}).get("request_sha256") != digest(host.model_dump(mode="json"))
            or claim.get("work_identity_sha256") != component_work_identity(host)
            or claim.get("transition", {}).get("prior_claim_raw_sha256") != transition.prior_claim_raw_sha256
            or auth.max_public_pairs != 0 or link.native_authority != transition.native_authority
            or link.native_derivation != transition.rank_pair.derivation):
        raise ValueError("Rank host completion changed its admitted technical transition")
    old = parse_correction_request_json(canonical_bytes(verify_artifact_binding(link.native_authority, roots).value))
    stable = {"schema_version", "parent_run_id", "parent_manifest", "correction_root_run_id", "root_manifest",
        "correction_ordinal", "page_id", "depiction_key", "parent_page_sha256", "owner", "kind", "affected_keys",
        "allowed_mutations", "preserved_records", "question_revisions", "inputs", "sources", "required_checks", "work_scope"}
    before, after = old.model_dump(mode="json"), host.model_dump(mode="json")
    if (any(before[key] != after[key] for key in stable)
            or component_work_identity(old) != component_work_identity(host)):
        raise ValueError("Rank host completion changed its immutable original work")
    result = qualify_retained_rank_completion(inputs, transition, roots=roots, library=library)
    if link.derivation_sha256 != digest(result.receipt.model_dump(mode="json")):
        raise ValueError("Rank host completion changed its reproduced native derivation")
    return result
