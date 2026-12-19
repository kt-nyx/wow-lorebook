"""Exact rank approvals settle typed obligations, not facts or publication."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_guide_cast import published, setup
from test_guide_cast_rank_coverage import decisions, pending_setup
from test_guide_entries import basis_for, entries_for

from pipeline.research.guide_authoring import _source_snapshot
from pipeline.research.guide_cast import RankOnlyCoverageProposal, finalize_cast_research
from pipeline.research.guide_entries import SelectionProposal, finalize_selection
from pipeline.research.guide_review import GuideSourceReview
from pipeline.research.guide_selection_corrections import (
    RankApprovalDelivery,
    RankSelectionReconciliation,
    SelectionRankObligation,
    rank_selection_bindings,
    reconcile_rank_coverage_selection,
    selection_rank_obligation_gaps,
)
from pipeline.research.models import Question
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import digest


def settlement_fixture(tmp_path, *, two_pending=False, unrelated_question=False, unrelated_gap=False):
    if two_pending:
        payload, options = setup(tmp_path, 2)
        questions, floor = [], {}
        for index, row in enumerate(payload.rows):
            question = Question(key=f"rank-{index}", question="What is the private encounter rank?",
                affected_keys=row.actor_keys, material=True, status="source_unavailable",
                evidence_ids=row.evidence_ids, next_discriminating_source_or_null="Independent rank account",
                resolution_or_null=None)
            marker = RankOnlyCoverageProposal(question_keys=[question.key], evidence_ids=row.evidence_ids,
                reason="Retain every independently required current guardian without asserting rank.")
            row.classification, row.rank_only_coverage = "unresolved", marker
            questions.append(question)
            floor[row.key] = marker
        options.update(source_questions=questions, rank_only_floor=floor)
    else:
        payload, options = pending_setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    if unrelated_gap:
        # Identical prose to an old derived gap must survive when another
        # independently retained obligation owns it. No string-removal trick.
        cast.gaps.append("Incomplete selected section: characters")
    basis = basis_for(options["library"], PageMetadata("instance-citadel", "instance", "Observed Citadel",
        "https://warcraft.wiki.gg/wiki/Observed_Citadel", parent_zone_id="zone-valley"),
        depiction="opening", representation="retail-citadel")
    questions = deepcopy(options["source_questions"])
    if unrelated_question:
        questions.append(questions[0].model_copy(update={"key": "initial-role",
            "question": "Is another initial relationship established?", "affected_keys": [cast.actors[0].id]}))
    entries = replace(entries_for(basis, cast=cast), source_questions=tuple(questions), gaps=tuple(cast.gaps))
    proposal = SelectionProposal.model_validate({"landmarks": [], "characters": [
        {"actor_id": actor.id, "safe_default_name": None, "default_name_evidence_ids": []}
        for actor in cast.actors], "coverage": [{"section": "characters", "complete": False,
        "evidence_ids": payload.source_coverage_evidence_ids,
        "reason": "Private rank remains unknown; no actor is omitted."}],
        "questions": [question.model_dump(mode="json") for question in questions]})
    selection = finalize_selection(proposal, basis=basis, entries=entries, library=options["library"])
    page, _ = published(cast)
    # The ordinary writer's frozen URLs come from selection, not guessed source identities.
    for actor in page.characters:
        spec = next(item for item in selection.characters if item.id == actor.id)
        actor.default.wiki_url = spec.default_identity.wiki_url
        actor.revealed.wiki_url = spec.revealed_identity.wiki_url
    review = GuideSourceReview(disposition="blocked", fields=[], projections=[], required_entries_reviewed=True,
        findings=[], open_questions=deepcopy(questions), notes=["Other publication gates remain independent."],
        rank_coverage_decisions=decisions(cast, page))
    packet = entries.source_packet
    delivery = RankApprovalDelivery(qualified_delivery_raw_sha256=digest({"fixture": "qualified exact review receipt"}),
        source_packet_sha256=digest(packet), source_snapshot_sha256=_source_snapshot(options["library"], entries.offered_evidence_ids),
        delivered_evidence_ids=sorted(entries.offered_evidence_ids), delivered_document_ids=sorted(entries.offered_documents))
    return SimpleNamespace(parent_proposal=proposal, original_proposal_payload=proposal.model_dump(mode="json"),
        parent_selection=selection, page=page, basis=basis, entries=entries, source_review=review,
        review_packet=packet, delivery=delivery, library=options["library"])


def request_for(fixture, *, discharge=None):
    return RankSelectionReconciliation(bindings=rank_selection_bindings(**vars(fixture)),
        parent_coverage_sha256=digest(fixture.original_proposal_payload["coverage"][0]),
        factual_membership_complete=True,
        provisional_obligations=[SelectionRankObligation(row_key=item.row_key,
            pending_sha256=digest(item.model_dump(mode="json")), question_bindings=deepcopy(item.question_bindings))
            for item in fixture.entries.cast.pending_rank_coverage],
        discharge_row_keys=discharge or [item.row_key for item in fixture.entries.cast.pending_rank_coverage],
        successor_coverage_reason="Every required actor is represented; exact independent approval settles only the rank-only selection obligation. The original rank remains unknown.")


def test_exact_approval_refinalizes_full_selection_without_rank_or_prose_mutation(tmp_path):
    f = settlement_fixture(tmp_path)
    before = (deepcopy(f.original_proposal_payload), f.page.model_dump(mode="json"),
              f.entries.cast.model_dump(mode="json"))
    request = request_for(f)
    result = reconcile_rank_coverage_selection(request, **vars(f))
    assert not f.parent_selection.inventory_complete and result.selection.inventory_complete
    assert result.proposal.coverage[0].complete
    assert result.proposal.characters == f.parent_proposal.characters
    assert result.proposal.questions == f.parent_proposal.questions
    assert result.proposal.questions[0].status == "source_unavailable" and result.proposal.questions[0].material
    assert f.entries.cast.rows[0].proposal.classification == "unresolved"
    assert (f.original_proposal_payload, f.page.model_dump(mode="json"),
            f.entries.cast.model_dump(mode="json")) == before
    receipt = result.receipt
    assert receipt.successor_obligations[0].state == "discharged"
    assert receipt.successor_obligations[0].approval_sha256 == digest(f.source_review.rank_coverage_decisions[0].model_dump(mode="json"))
    assert receipt.writing_calls == 0 and not receipt.publication_approved
    assert receipt.binding_only_revalidation and not receipt.prose_changed
    assert receipt.fresh_whole_guide_review_required
    assert receipt.preserved_page_sha256 == digest(f.page.model_dump(mode="json"))
    assert receipt.successor_selection_sha256 != receipt.parent_bindings.parent_selection_sha256


def test_historical_boolean_and_reason_never_manufacture_an_obligation(tmp_path):
    f = settlement_fixture(tmp_path)
    raw = request_for(f).model_dump(mode="json")
    raw["provisional_obligations"] = []
    with pytest.raises(ValidationError):
        RankSelectionReconciliation.model_validate(raw)
    assert selection_rank_obligation_gaps([]) == []
    assert not finalize_selection(f.parent_proposal, basis=f.basis, entries=f.entries, library=f.library).inventory_complete


@pytest.mark.parametrize("changed", ["page", "cast", "pending", "question", "approval", "coverage", "delivery",
                                     "reader_view", "capture_view", "registry"])
def test_stale_exact_parent_bindings_refuse_before_settlement(tmp_path, changed):
    f = settlement_fixture(tmp_path)
    request = request_for(f)
    if changed == "page":
        f.page.overview.text += " Different text."
    elif changed == "cast":
        f.entries.cast.actors[0].proposal.roles[0].reason += " Changed role qualification."
    elif changed == "pending":
        f.entries.cast.pending_rank_coverage[0].proposal.reason += " Changed risk scope."
    elif changed == "question":
        f.parent_proposal.questions[0].material = False
    elif changed == "approval":
        f.source_review.rank_coverage_decisions[0].reason += " Different decision."
    elif changed == "coverage":
        f.original_proposal_payload["coverage"][0]["reason"] += " Changed historical reason."
    elif changed == "reader_view":
        f.library.view_digest = "0" * 64
    elif changed == "capture_view":
        f.library.source_view_ref = "0" * 64
    elif changed == "registry":
        next(iter(f.library._documents.values()))["name"] += " Changed header."
    else:
        f.delivery.qualified_delivery_raw_sha256 = "0" * 64
    with pytest.raises(ValueError):
        reconcile_rank_coverage_selection(request, **vars(f))


@pytest.mark.parametrize("failure", ["missing", "rejected", "stale_page", "stale_cast", "stale_pending", "duplicate", "broad", "unread"])
def test_an_exactly_bound_but_invalid_independent_approval_still_refuses(tmp_path, failure):
    f = settlement_fixture(tmp_path)
    decision = f.source_review.rank_coverage_decisions[0]
    if failure == "missing":
        f.source_review.rank_coverage_decisions = []
    elif failure == "rejected":
        decision.disposition = "reject"
    elif failure.startswith("stale_"):
        setattr(decision, failure.removeprefix("stale_") + "_sha256", "0" * 64)
    elif failure == "duplicate":
        f.source_review.rank_coverage_decisions.append(decision.model_copy(deep=True))
    elif failure == "broad":
        f.source_review.rank_coverage_decisions.append(decision.model_copy(update={"row_key": "unrelated-row"}))
    else:
        decision.evidence_ids = ["unread-original"]
    with pytest.raises(ValueError):
        reconcile_rank_coverage_selection(request_for(f), **vars(f))


def test_approval_must_have_been_delivered_its_actual_rank_proof(tmp_path):
    f = settlement_fixture(tmp_path, two_pending=True)
    proof = f.source_review.rank_coverage_decisions[0].evidence_ids[0]
    f.delivery.delivered_evidence_ids.remove(proof)
    f.delivery.source_snapshot_sha256 = _source_snapshot(f.library, f.delivery.delivered_evidence_ids)
    with pytest.raises(ValueError, match="not delivered"):
        reconcile_rank_coverage_selection(request_for(f), **vars(f))


@pytest.mark.parametrize("failure", ["question", "invented_row", "already_discharged", "broader_kind"])
def test_fresh_reconciliation_cannot_broaden_or_self_approve_the_obligation(tmp_path, failure):
    f = settlement_fixture(tmp_path)
    raw = request_for(f).model_dump(mode="json")
    obligation = raw["provisional_obligations"][0]
    if failure == "question":
        obligation["question_bindings"][0]["question_revision_sha256"] = "0" * 64
    elif failure == "invented_row":
        raw["discharge_row_keys"].append("unrelated-row")
    elif failure == "broader_kind":
        obligation["kind"] = "initial_role_or_rank"
    else:
        obligation.update(state="discharged", approval_sha256="0" * 64)
    with pytest.raises(ValueError):
        reconcile_rank_coverage_selection(RankSelectionReconciliation.model_validate(raw), **vars(f))


@pytest.mark.parametrize("unrelated_question,unrelated_gap", [(True, False), (False, True), (True, True)])
def test_nonrank_questions_and_other_coverage_requirements_remain_blocking(tmp_path, unrelated_question, unrelated_gap):
    f = settlement_fixture(tmp_path, unrelated_question=unrelated_question, unrelated_gap=unrelated_gap)
    result = reconcile_rank_coverage_selection(request_for(f), **vars(f))
    assert result.receipt.successor_obligations[0].state == "discharged"
    assert not result.selection.inventory_complete
    if unrelated_question:
        assert "Is another initial relationship established?" in result.selection.inventory_gaps
    if unrelated_gap:
        assert "Incomplete selected section: characters" in result.selection.inventory_gaps
    assert result.proposal.questions == f.parent_proposal.questions
    assert not result.receipt.publication_approved


def test_settlement_of_one_row_does_not_discharge_another_explicit_obligation(tmp_path):
    f = settlement_fixture(tmp_path, two_pending=True)
    first, second = f.entries.cast.pending_rank_coverage
    result = reconcile_rank_coverage_selection(request_for(f, discharge=[first.row_key]), **vars(f))
    states = {item.row_key: item.state for item in result.receipt.successor_obligations}
    assert states == {first.row_key: "discharged", second.row_key: "pending"}
    assert not result.selection.inventory_complete
    assert selection_rank_obligation_gaps(result.receipt.successor_obligations) == [
        "Unsettled rank-only selection obligation: " + second.row_key]


@pytest.mark.parametrize("unrequested", ["missing", "rejected"])
def test_unrequested_approval_blocks_only_its_own_pending_obligation(tmp_path, unrequested):
    f = settlement_fixture(tmp_path, two_pending=True)
    first, second = f.entries.cast.pending_rank_coverage
    if unrequested == "missing":
        f.source_review.rank_coverage_decisions = f.source_review.rank_coverage_decisions[:1]
    else:
        f.source_review.rank_coverage_decisions[1].disposition = "reject"
    before = (f.entries.cast.model_dump(mode="json"), f.page.model_dump(mode="json"),
              [question.model_dump(mode="json") for question in f.parent_proposal.questions])
    result = reconcile_rank_coverage_selection(request_for(f, discharge=[first.row_key]), **vars(f))
    assert [(item.row_key, item.state) for item in result.receipt.successor_obligations] == [
        (first.row_key, "discharged"), (second.row_key, "pending")]
    assert not result.selection.inventory_complete
    assert "Unsettled rank-only selection obligation: " + second.row_key in result.selection.inventory_gaps
    assert (f.entries.cast.model_dump(mode="json"), f.page.model_dump(mode="json"),
            [question.model_dump(mode="json") for question in result.proposal.questions]) == before


def test_unrequested_stale_decision_still_fails_its_original_authentication(tmp_path):
    f = settlement_fixture(tmp_path, two_pending=True)
    f.source_review.rank_coverage_decisions[1].pending_sha256 = "0" * 64
    first = f.entries.cast.pending_rank_coverage[0]
    with pytest.raises(ValueError, match="exact records"):
        reconcile_rank_coverage_selection(request_for(f, discharge=[first.row_key]), **vars(f))


def test_missing_actor_and_changed_public_role_are_not_rank_only_changes(tmp_path):
    f = settlement_fixture(tmp_path)
    f.page.characters = []
    with pytest.raises(ValueError, match="character|actor|records"):
        reconcile_rank_coverage_selection(request_for(f), **vars(f))
    f = settlement_fixture(tmp_path / "role")
    f.page.characters[0].initial_roles.shared = "enemy"
    with pytest.raises(ValueError, match="character|role|metadata"):
        reconcile_rank_coverage_selection(request_for(f), **vars(f))


def test_changed_original_source_cannot_be_hidden_by_a_current_selection_snapshot(tmp_path):
    f = settlement_fixture(tmp_path)
    request = request_for(f)
    f.library._records[f.delivery.delivered_evidence_ids[0]]["text"] += " Altered source."
    with pytest.raises(ValueError, match="originals changed"):
        reconcile_rank_coverage_selection(request, **vars(f))


def test_successor_still_needs_original_section_coverage_proof(tmp_path):
    f = settlement_fixture(tmp_path)
    f.parent_proposal.coverage[0].evidence_ids = []
    f.original_proposal_payload = f.parent_proposal.model_dump(mode="json")
    f.parent_selection = finalize_selection(f.parent_proposal, basis=f.basis, entries=f.entries, library=f.library)
    with pytest.raises(ValueError, match="completeness requires original"):
        reconcile_rank_coverage_selection(request_for(f), **vars(f))


def test_approval_for_another_original_cannot_stand_in_for_its_rank_risk(tmp_path):
    f = settlement_fixture(tmp_path, two_pending=True)
    f.source_review.rank_coverage_decisions[0].evidence_ids = (
        f.source_review.rank_coverage_decisions[1].evidence_ids[:])
    with pytest.raises(ValueError, match="original encounter-risk proof"):
        reconcile_rank_coverage_selection(request_for(f), **vars(f))
