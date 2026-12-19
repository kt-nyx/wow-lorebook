"""Host rank results reproduce qualified domain decisions, not receipt labels."""

from copy import deepcopy

import pytest
from test_guide_rank_settlement import request_for, settlement_fixture

from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_entries import SelectionProposal
from pipeline.research.guide_selection_corrections import (
    HostRankSelectionDerivation,
    make_rank_selection_derivation,
    verify_rank_selection_derivation,
)
from pipeline.research.runtime import digest


def producer_for(reconciliation):
    # Only a unit descriptor; real native/binding authentication is loader work.
    return GuideArtifactBinding(root_id="qualified-unit-fixture", path="editorial/rank-reconciliation.json",
        raw_sha256=digest("fixture native phase bytes"),
        canonical_payload_sha256=digest(reconciliation.model_dump(mode="json")))


def test_host_derivation_roundtrip_replays_exact_result_preserving_unknowns_and_prose(tmp_path):
    fixture = settlement_fixture(tmp_path)
    reconciliation = request_for(fixture)
    producer = producer_for(reconciliation)
    before = (fixture.page.model_dump(mode="json"), fixture.parent_proposal.model_dump(mode="json"),
              fixture.entries.cast.model_dump(mode="json"))
    wrapper = make_rank_selection_derivation(reconciliation, producer_phase=producer, **vars(fixture))
    retained = HostRankSelectionDerivation.model_validate_json(wrapper.model_dump_json())
    result = verify_rank_selection_derivation(retained, reconciliation, producer_phase=producer, **vars(fixture))
    assert result.selection.inventory_complete
    assert result.owner_inputs is None  # Only the authenticated coordinator may attach authority.
    assert result.proposal == SelectionProposal.model_validate(wrapper.payload)
    assert result.receipt == wrapper.receipt
    assert result.proposal.questions == fixture.parent_proposal.questions
    assert result.proposal.questions[0].status == "source_unavailable"
    assert result.receipt.preserved_page_sha256 == digest(before[0])
    assert result.receipt.prose_changed is False and result.receipt.publication_approved is False
    assert wrapper.producer_payload_sha256 == digest(reconciliation.model_dump(mode="json"))
    assert "factual_membership_complete" not in wrapper.payload
    assert (fixture.page.model_dump(mode="json"), fixture.parent_proposal.model_dump(mode="json"),
            fixture.entries.cast.model_dump(mode="json")) == before


@pytest.mark.parametrize("changed", ["producer", "producer_payload", "proposal", "selection", "receipt",
                                     "proposal_hash", "receipt_hash"])
def test_self_rehashed_saved_derivation_cannot_replace_recomputed_result(tmp_path, changed):
    fixture = settlement_fixture(tmp_path)
    reconciliation = request_for(fixture)
    producer = producer_for(reconciliation)
    raw = make_rank_selection_derivation(reconciliation, producer_phase=producer, **vars(fixture)).model_dump(mode="json")
    if changed == "producer":
        raw["producer_phase"]["raw_sha256"] = digest("different native phase")
    elif changed == "producer_payload":
        raw["producer_payload_sha256"] = digest("different native reconciliation")
    elif changed == "proposal":
        raw["payload"]["coverage"][0]["reason"] = "A different host claim."
        raw["payload_sha256"] = digest(raw["payload"])
    elif changed == "selection":
        raw["selection"]["inventory_gaps"].append("A fabricated gap.")
        raw["selection_sha256"] = digest(raw["selection"])
    elif changed == "receipt":
        raw["receipt"]["remaining_gaps"].append("A different reconciliation result.")
        raw["receipt_sha256"] = digest(raw["receipt"])
    else:
        raw["payload_sha256" if changed == "proposal_hash" else "receipt_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="differs from its exact qualified producer"):
        verify_rank_selection_derivation(raw, reconciliation, producer_phase=producer, **vars(fixture))


@pytest.mark.parametrize("changed", ["approval", "page", "source"])
def test_saved_wrapper_does_not_carry_approval_onto_changed_context(tmp_path, changed):
    fixture = settlement_fixture(tmp_path)
    reconciliation = request_for(fixture)
    producer = producer_for(reconciliation)
    wrapper = make_rank_selection_derivation(reconciliation, producer_phase=producer, **vars(fixture))
    before = deepcopy(wrapper.model_dump(mode="json"))
    if changed == "approval":
        fixture.source_review.rank_coverage_decisions[0].disposition = "reject"
    elif changed == "page":
        fixture.page.overview.text += " Altered prose."
    else:
        fixture.library._records[fixture.delivery.delivered_evidence_ids[0]]["text"] += " Altered original."
    with pytest.raises(ValueError):
        verify_rank_selection_derivation(wrapper, reconciliation, producer_phase=producer, **vars(fixture))
    assert wrapper.model_dump(mode="json") == before
