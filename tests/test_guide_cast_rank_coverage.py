"""Conservative inclusion never invents rank or waives other actor obligations."""

from __future__ import annotations

from dataclasses import replace

import pytest
from pydantic import ValidationError

from pipeline.research.guide_cast import (
    RankCoverageDecision,
    RankOnlyCoverageProposal,
    finalize_cast_research,
    provisional_rank_question_keys,
    rank_coverage_inputs,
    validate_rank_coverage_decisions,
)
from pipeline.research.models import Question
from tests.test_guide_cast import check, published, setup


def pending_setup(tmp_path, **setup_options):
    if not setup_options.get("first_later_created") and "first_presence" not in setup_options:
        setup_options["first_presence"] = (
            "<p>Guard 1 is a current guardian in Observed Citadel and an ally to both Alliance and Horde. "
            "The current encounter account describes Guard 1 defending the citadel gate during an invasion, "
            "but does not establish whether the encounter is ranked as a boss or mini-boss.</p>")
    payload, options = setup(tmp_path, 1, **setup_options)
    row = payload.rows[0]
    question = Question(key="private-rank", question="Does the current guardian have a required encounter rank?",
        affected_keys=["guard-1"], material=True, next_discriminating_source_or_null="Current encounter description",
        status="source_unavailable", evidence_ids=row.evidence_ids, resolution_or_null=None)
    marker = RankOnlyCoverageProposal(question_keys=[question.key], evidence_ids=row.evidence_ids,
        reason="Current guardian protects the gate in an encounter context; conservative inclusion avoids a coverage loss while its private rank stays unknown.")
    row.classification = "unresolved"
    row.rank_only_coverage = marker
    options.update(rank_only_floor={row.key: marker}, source_questions=[question])
    return payload, options


def decisions(cast, page):
    return [RankCoverageDecision(row_key=item["pending"]["row_key"], pending_sha256=item["pending_sha256"],
        cast_sha256=item["cast_sha256"], page_sha256=item["page_sha256"], disposition="approve",
        evidence_ids=item["pending"]["proposal"]["evidence_ids"], reason="Original current risk supports mandatory coverage without a rank claim.")
        for item in rank_coverage_inputs(cast, page)]


def validate(cast, page, review, options):
    return validate_rank_coverage_decisions(cast, page, review, library=options["library"],
        offered_evidence_ids=options["offered_evidence_ids"], offered_documents=options["offered_documents"])


def test_conservative_mapping_is_required_without_false_rank_or_resolution(tmp_path):
    payload, options = pending_setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    assert not cast.gaps
    assert cast.rows[0].proposal.classification == "unresolved"
    assert cast.inventory.actors[0].inclusion == "required"
    assert cast.inventory.actors[0].encounter_classification == "other"
    assert options["source_questions"][0].status == "source_unavailable"
    assert provisional_rank_question_keys(cast, options["source_questions"]) == {"private-rank"}
    page, proofs = published(cast)
    assert validate(cast, page, [], options)
    assert not validate(cast, page, decisions(cast, page), options)
    assert check(page, cast, proofs, options).disposition == "blocked"


def test_caster_cannot_grant_or_demote_independent_conservative_coverage(tmp_path):
    payload, options = pending_setup(tmp_path)
    with pytest.raises(ValueError, match="cannot grant"):
        finalize_cast_research(payload, **{**options, "rank_only_floor": {}})
    payload.rows[0].rank_only_coverage = None
    with pytest.raises(ValueError, match="cannot grant"):
        finalize_cast_research(payload, **options)


@pytest.mark.parametrize("change", ["question", "scope", "material", "missing", "resolved"])
def test_exact_question_binding_cannot_project_other_obligations(tmp_path, change):
    payload, options = pending_setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    questions = [question.model_copy(deep=True) for question in options["source_questions"]]
    if change == "question":
        questions[0].question = "Is this actor actually present now?"
    elif change == "scope":
        questions[0].affected_keys.append("another-actor")
    elif change == "material":
        questions[0].material = False
    elif change == "resolved":
        questions[0].status = "resolved"
        questions[0].resolution_or_null = "The actor has been included, so its private rank is considered settled."
    else:
        questions = []
    with pytest.raises(ValueError, match="question"):
        provisional_rank_question_keys(cast, questions)


@pytest.mark.parametrize("changed", [False, True])
def test_floor_cannot_silently_merge_duplicate_new_question_keys(tmp_path, changed):
    from pipeline.research.guide_entries import RosterFloorPayload

    _payload, options = pending_setup(tmp_path)
    question = options["source_questions"][0]
    duplicate = question.model_copy(deep=True)
    if changed:
        duplicate.question = "Is the actor present in this incarnation?"
    with pytest.raises(ValidationError, match="repeats a source question key"):
        RosterFloorPayload(rows=[], inspected_evidence_ids=[], source_coverage_evidence_ids=[],
            questions=[question, duplicate])


def test_unrelated_hard_source_and_presence_gaps_survive_pending_rank(tmp_path):
    payload, options = pending_setup(tmp_path)
    payload.source_gaps = ["Current identity still needs proof"]
    payload.actors[0].candidate.scope.applicability = "unresolved"
    cast = finalize_cast_research(payload, **options)
    assert "Current identity still needs proof" in cast.gaps
    assert any("presence scope" in gap for gap in cast.gaps)


def test_missing_actor_record_and_stale_review_do_not_qualify(tmp_path):
    payload, options = pending_setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    page, _ = published(cast)
    approval = decisions(cast, page)
    approval[0].page_sha256 = "0" * 64
    with pytest.raises(ValueError, match="exact records"):
        validate(cast, page, approval, options)
    page.characters = []
    assert validate(cast, page, decisions(cast, page), options)


def test_rank_only_floor_rejects_missing_mapping_or_unscoped_question(tmp_path):
    payload, options = pending_setup(tmp_path)
    payload.rows[0].actor_keys = []
    with pytest.raises(ValidationError, match="real actor"):
        finalize_cast_research(payload, **options)
    payload, options = pending_setup(tmp_path / "other")
    options["source_questions"][0].affected_keys = ["another-actor"]
    with pytest.raises(ValueError, match="scoped"):
        finalize_cast_research(payload, **options)


def test_floor_known_page_scope_needs_no_invented_actor_identifiers(tmp_path):
    payload, options = pending_setup(tmp_path)
    options["source_questions"][0].affected_keys = ["instance-citadel"]
    cast = finalize_cast_research(payload, **options)
    assert cast.pending_rank_coverage[0].original_questions == options["source_questions"]
    assert provisional_rank_question_keys(cast, options["source_questions"]) == {"private-rank"}


def test_selection_can_write_with_rank_pending_but_other_question_remains_hard(tmp_path):
    from pipeline.research.guide_entries import SelectionProposal, finalize_selection
    from pipeline.research.projection import PageMetadata
    from tests.test_guide_entries import basis_for, entries_for

    payload, options = pending_setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    basis = basis_for(options["library"], PageMetadata("instance-citadel", "instance", "Observed Citadel",
        "https://warcraft.wiki.gg/wiki/Observed_Citadel", parent_zone_id="zone-valley"),
        depiction="opening", representation="retail-citadel")
    entries = replace(entries_for(basis, cast=cast), source_questions=tuple(options["source_questions"]))
    proposal = SelectionProposal.model_validate(dict(landmarks=[], characters=[dict(actor_id=cast.actors[0].id,
        safe_default_name=None, default_name_evidence_ids=[])], coverage=[dict(section="characters", complete=True,
        evidence_ids=payload.rows[0].evidence_ids, reason="Qualified current mandatory actor is represented.")],
        questions=[question.model_dump(mode="json") for question in options["source_questions"]]))
    selection = finalize_selection(proposal, basis=basis, entries=entries, library=options["library"])
    assert selection.inventory_complete
    assert proposal.questions[0].status == "source_unavailable"
    extra = proposal.questions[0].model_copy(update={"key": "current-presence", "question": "Is another figure present?"})
    proposal.questions.append(extra)
    selection = finalize_selection(proposal, basis=basis, entries=entries, library=options["library"])
    assert not selection.inventory_complete
    assert "Is another figure present?" in selection.inventory_gaps


@pytest.mark.parametrize("mutation", ["rejected", "duplicate", "unknown_row", "unread", "stale_cast", "stale_pending"])
def test_source_decision_failures_never_qualify_pending_coverage(tmp_path, mutation):
    payload, options = pending_setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    page, _ = published(cast)
    review = decisions(cast, page)
    if mutation == "rejected":
        review[0].disposition = "reject"
        assert validate(cast, page, review, options)
        return
    if mutation == "duplicate":
        review.append(review[0])
    elif mutation == "unknown_row":
        review[0].row_key = "another-row"
    elif mutation == "unread":
        review[0].evidence_ids = ["unread-original"]
    elif mutation == "stale_cast":
        review[0].cast_sha256 = "0" * 64
    else:
        review[0].pending_sha256 = "0" * 64
    with pytest.raises(ValueError):
        validate(cast, page, review, options)


def test_rejection_can_cite_new_contradictory_original_without_risk_proof_overlap(tmp_path):
    payload, options = pending_setup(tmp_path, first_presence=(
        "<p>Guard 1 is a current guardian in Observed Citadel and an ally to both factions. "
        "An encounter account places Guard 1 at the gate but leaves its rank uncertain.</p>"
        "<p>Guard 2 is a current guardian in Observed Citadel and an enemy to both factions. "
        "The current roster correction says Guard 1 is a clerical visitor, rather than an encounter defender.</p>"))
    cast = finalize_cast_research(payload, **options)
    page, _ = published(cast)
    review = decisions(cast, page)
    review[0].disposition = "reject"
    review[0].evidence_ids = payload.rows[1].evidence_ids
    review[0].reason = "The separately read roster correction contradicts the proposed encounter-risk basis."
    assert not set(review[0].evidence_ids).intersection(cast.pending_rank_coverage[0].proposal.evidence_ids)
    assert validate(cast, page, review, options)
    review[0].disposition = "approve"
    with pytest.raises(ValueError, match="encounter-risk proof"):
        validate(cast, page, review, options)
