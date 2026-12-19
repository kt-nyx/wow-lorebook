"""Native pending metadata cannot stand in for a requalified host discharge."""

import pytest
from test_guide_rank_settlement import request_for, settlement_fixture

from pipeline.research.guide_selection_corrections import (
    finalize_host_rank_discharge,
    pending_selection_rank_obligations,
    qualify_host_rank_discharge,
    validate_host_rank_discharge,
    validate_pending_selection_rank_obligations,
)


def drafting_owner(tmp_path, *, question_text=None, **kwargs):
    from pipeline.research.guide_entries import finalize_selection
    from pipeline.research.guide_owner_inputs import _verified_owner_inputs

    f = settlement_fixture(tmp_path, **kwargs)
    if question_text is not None:
        for question in [*f.entries.source_questions, *f.parent_proposal.questions]:
            if question.key == "initial-role":
                question.question = question_text
    f.parent_proposal.coverage[0].provisional_obligations = pending_selection_rank_obligations(
        f.entries.cast, f.parent_proposal.questions)
    f.parent_selection = finalize_selection(f.parent_proposal, basis=f.basis, entries=f.entries, library=f.library)
    records = {key: {name: value for name, value in f.library.record(key).items() if name != "pointer"}
        for key in set(f.basis.offered_evidence_ids) | set(f.entries.offered_evidence_ids)}
    owner = _verified_owner_inputs(basis=f.basis, entries=f.entries, library=f.library, records=records,
        by_owner={"basis": set(f.basis.offered_evidence_ids), "entries": set(records), "selection": set(records)},
        selection_proposal=f.parent_proposal, selection=f.parent_selection)
    return f, owner


def test_rank_only_plan_defers_exact_dependencies_without_rewriting_inventory_or_unknowns(tmp_path):
    from copy import deepcopy

    from pipeline.research.guide_authoring import (
        PlanProposalV2,
        finalize_guide_plan,
        owner_question_maps,
        plan_phase,
    )
    from pipeline.research.guide_public_selection import (
        EffectivePublicObligations,
        PublicOwnerDependency,
    )
    from pipeline.research.guide_question_dependencies import (
        OwnerQuestionRef,
        PlanQuestionDependency,
    )
    from pipeline.research.guide_selection_corrections import provisional_rank_drafting
    from pipeline.research.runtime import digest

    f, owner = drafting_owner(tmp_path)
    before = deepcopy((f.parent_selection.model_dump(mode="json"), f.entries.cast.model_dump(mode="json"),
        f.parent_proposal.model_dump(mode="json")))
    readiness = provisional_rank_drafting(owner, owner.selection)
    assert readiness is not None
    origins, current = owner_question_maps(f.basis, owner)
    identity, question = next(iter(current.items()))
    assert readiness.permits_question(identity, question)
    effective = EffectivePublicObligations(page_id=f.basis.metadata.id, selection_sha256="f" * 64,
        meanings=(), functional_obligations=(), source_constraints=(), remaining_dependencies=(
            PublicOwnerDependency(owner=identity[0], question=question),), remaining_omissions=(),
        public_brief=f.basis.brief, public_boundary=f.basis.boundary, superseded_obligation_ids=())
    dependency = PlanQuestionDependency(key="private-rank", question_ref=OwnerQuestionRef(owner=identity[0],
        key=identity[1], question_sha256=digest(origins[identity].model_dump(mode="json"))),
        dependent_keys=(owner.selection.characters[0].id,))
    proof = next(iter(owner.authorized_original_ids))
    proposal = PlanProposalV2(main_story="The guardians keep the observed citadel.", chapters=[dict(id="guardians",
        purpose="Explain the current guardians.", developments=["The guardians have a supported local purpose."],
        introductions=[], transition_to_next=None, account_keys=[], evidence_ids=[proof])],
        question_dependencies=[dependency], source_gap_requests=[])
    args = dict(selection=owner.selection, depiction_key="opening", library=f.library,
        offered_evidence_ids=owner.authorized_original_ids, required_account_keys=[], allowed_account_keys=[],
        effective_public_obligations=effective, origin_questions=origins, current_questions=current, owner_inputs=owner)
    old = finalize_guide_plan(proposal, **args)
    assert old.gaps  # Context-absent historical plans retain their old grade.
    plan = finalize_guide_plan(proposal, **args, rank_drafting_context=readiness.packet())
    assert not plan.gaps
    assert plan.question_dependencies == plan.remaining_question_dependencies == [dependency]
    assert effective.remaining_dependencies[0].question.status == "source_unavailable"
    assert effective.blockers and not readiness.effective_blockers(effective)
    assert not owner.selection.inventory_complete
    assert finalize_guide_plan(proposal, **args, rank_drafting_context=readiness.packet()) == plan
    captured = {}

    class Planner:
        def save(self, *args):
            pass

        def phase(self, *args, **kwargs):
            captured.update(model=args[3], instruction=args[4], packet=args[5])
            return captured

    plan_phase(Planner(), selection=owner.selection, depiction_key="opening",
        packet={"provisional_rank_drafting": readiness.packet(), "source_records": list(owner.source_records.values())},
        max_turns=1, allow_source_tools=False, effective_public_obligations=effective,
        owner_questions=current, origin_questions=origins)
    assert captured["model"] is PlanProposalV2
    assert captured["packet"]["provisional_rank_drafting"] == readiness.packet()
    assert "retain its exact rank-question references in question_dependencies unchanged" in captured["instruction"]
    altered = readiness.packet()
    altered["pending_questions"][0]["question_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="exact verified selected owner"):
        finalize_guide_plan(proposal, **args, rank_drafting_context=altered)
    assert before == (f.parent_selection.model_dump(mode="json"), f.entries.cast.model_dump(mode="json"),
        f.parent_proposal.model_dump(mode="json"))


@pytest.mark.parametrize("problem", ["unrelated_question", "unrelated_gap"])
def test_rank_drafting_never_clears_another_material_gap(tmp_path, problem):
    from pipeline.research.guide_selection_corrections import provisional_rank_drafting

    _, owner = drafting_owner(tmp_path, **{problem: True})
    assert provisional_rank_drafting(owner, owner.selection) is None


def test_unbound_material_question_cannot_hide_behind_identical_rank_gap_text(tmp_path):
    from pipeline.research.guide_selection_corrections import provisional_rank_drafting

    _, owner = drafting_owner(tmp_path, unrelated_question=True,
        question_text="Incomplete selected section: characters")
    assert provisional_rank_drafting(owner, owner.selection) is None


def test_historical_plan_keeps_original_multiple_dependency_gap_order(tmp_path):
    from pipeline.research.guide_authoring import (
        PlanProposalV2,
        finalize_guide_plan,
        owner_question_maps,
    )
    from pipeline.research.guide_public_selection import (
        EffectivePublicObligations,
        PublicOwnerDependency,
    )
    from pipeline.research.guide_question_dependencies import (
        OwnerQuestionRef,
        PlanQuestionDependency,
    )
    from pipeline.research.runtime import digest

    f, owner = drafting_owner(tmp_path, unrelated_question=True)
    origins, current = owner_question_maps(f.basis, owner)
    identities = sorted(current, reverse=True)
    assert len(identities) == 2
    effective = EffectivePublicObligations(page_id=f.basis.metadata.id, selection_sha256="f" * 64,
        meanings=(), functional_obligations=(), source_constraints=(), remaining_dependencies=tuple(
            PublicOwnerDependency(owner=identity[0], question=current[identity]) for identity in identities),
        remaining_omissions=(), public_brief=f.basis.brief, public_boundary=f.basis.boundary, superseded_obligation_ids=())
    proof = next(iter(owner.authorized_original_ids))
    proposal = PlanProposalV2(main_story="The guardians keep the observed citadel.", chapters=[dict(id="guardians",
        purpose="Explain the current guardians.", developments=["The guardians have a supported local purpose."],
        introductions=[], transition_to_next=None, account_keys=[], evidence_ids=[proof])],
        question_dependencies=[PlanQuestionDependency(key="dependency-" + str(index), question_ref=OwnerQuestionRef(
            owner=identity[0], key=identity[1], question_sha256=digest(origins[identity].model_dump(mode="json"))),
            dependent_keys=(owner.selection.characters[0].id,)) for index, identity in enumerate(identities)],
        source_gap_requests=[])
    plan = finalize_guide_plan(proposal, selection=owner.selection, depiction_key="opening", library=f.library,
        offered_evidence_ids=owner.authorized_original_ids, required_account_keys=[], allowed_account_keys=[],
        effective_public_obligations=effective, origin_questions=origins, current_questions=current, owner_inputs=owner)
    expected = [f"Unresolved owner question: {owner_name}:{key}" for owner_name, key in identities]
    assert [gap for gap in plan.gaps if gap in expected] == expected


def test_rank_drafting_requires_exact_current_typed_pending_metadata(tmp_path):
    from pipeline.research.guide_selection_corrections import provisional_rank_drafting

    _, owner = drafting_owner(tmp_path)
    owner.selection_proposal.coverage[0].provisional_obligations = []
    with pytest.raises(ValueError):
        provisional_rank_drafting(owner, owner.selection)


@pytest.mark.parametrize("approved", [False, True])
def test_provisional_manuscript_review_still_requires_real_page_bound_rank_approval(tmp_path, approved):
    from test_guide_authoring import draft_for, plan_for
    from test_guide_rank_coverage_review import decision
    from test_guide_review import GuideSourceReview, ReviewRun

    from pipeline.research.guide_authoring import finalize_author_draft, finalize_guide_plan
    from pipeline.research.guide_review import review_guide
    from pipeline.research.guide_selection_corrections import provisional_rank_drafting

    f, owner = drafting_owner(tmp_path)
    proof = next(iter(owner.authorized_original_ids))
    _, _, proposal = plan_for(f.page, f.library, list(f.library._records.values()), selection=owner.selection)
    proposal.single_chapter_justification = "This one local account explains the guarded place."
    proposal.single_chapter_evidence_ids = [proof]
    accounts = {key for chapter in proposal.chapters for key in chapter.account_keys}
    readiness = provisional_rank_drafting(owner, owner.selection)
    plan = finalize_guide_plan(proposal, selection=owner.selection, depiction_key="opening", library=f.library,
        offered_evidence_ids=owner.authorized_original_ids, required_account_keys=accounts, allowed_account_keys=accounts,
        owner_inputs=owner, rank_drafting_context=readiness.packet())
    assert not plan.gaps
    draft = finalize_author_draft(draft_for(f.page, proof), prepared_plan=plan, selection=owner.selection,
        library=f.library, offered_evidence_ids=owner.authorized_original_ids, lore_targets=[])
    assert draft.structurally_complete

    def answer(model, data, packet):
        if model is GuideSourceReview and approved:
            data["rank_coverage_decisions"] = [decision(record) for record in packet["rank_coverage_inputs"]]

    run = ReviewRun(proof, answer)
    run.library = f.library
    result = review_guide(run, prepared_draft=draft, selection=owner.selection, prepared_plan=plan,
        basis=f.basis, cast=f.entries.cast, owner_inputs=owner)
    assert result.passed is approved
    assert bool(result.rank_coverage_gaps) is not approved
    assert not owner.selection.inventory_complete
    assert owner.selection_proposal.coverage[0].provisional_obligations[0].state == "pending"
    assert owner.selection_proposal.questions[0].status == "source_unavailable"


def test_real_selection_finalizer_clears_only_host_requalified_rank_obligation(tmp_path):
    from pipeline.research.guide_entries import SelectionProposal, finalize_selection

    f = settlement_fixture(tmp_path)
    token = qualify_host_rank_discharge(request_for(f), **vars(f))
    provisional = SelectionProposal.model_validate(token.successor_proposal_payload)
    pending = finalize_selection(provisional, basis=f.basis, entries=f.entries, library=f.library)
    assert not pending.inventory_complete
    result = finalize_host_rank_discharge(token, basis=f.basis, entries=f.entries, library=f.library)
    assert result.selection.inventory_complete
    assert result.proposal == provisional  # Native proposal retains pending-only facts.
    assert all(row.state == "discharged" for row in result.receipt.successor_obligations)
    assert result.proposal.questions == f.parent_proposal.questions


def test_generated_obligations_bind_actual_independent_rows_and_original_unknowns(tmp_path):
    f = settlement_fixture(tmp_path)
    rows = pending_selection_rank_obligations(f.entries.cast, f.parent_proposal.questions)
    assert rows == request_for(f).provisional_obligations
    assert rows[0].state == "pending" and rows[0].approval_sha256 is None
    assert f.parent_proposal.questions[0].status == "source_unavailable"
    assert validate_pending_selection_rank_obligations([], cast=f.entries.cast,
        questions=f.parent_proposal.questions) == []  # Historical absence stays explicit.
    with pytest.raises(ValueError, match="pending-only"):
        validate_pending_selection_rank_obligations([], cast=f.entries.cast,
            questions=f.parent_proposal.questions, require_current_rows=True)


def test_native_discharge_flag_is_refused_even_with_an_approval_hash(tmp_path):
    f = settlement_fixture(tmp_path)
    rows = pending_selection_rank_obligations(f.entries.cast, f.parent_proposal.questions)
    rows[0].state, rows[0].approval_sha256 = "discharged", "0" * 64
    with pytest.raises(ValueError, match="pending-only"):
        validate_pending_selection_rank_obligations(rows, cast=f.entries.cast,
            questions=f.parent_proposal.questions)


def test_host_discharge_is_requalified_before_creation_and_finalizer_use(tmp_path):
    f = settlement_fixture(tmp_path)
    request = request_for(f)
    token = qualify_host_rank_discharge(request, **vars(f))
    states = validate_host_rank_discharge(token, proposal_payload=token.successor_proposal_payload,
        basis=f.basis, entries=f.entries, library=f.library)
    assert states[0].state == "discharged"
    assert token.successor_proposal_payload["coverage"][0]["provisional_obligations"][0]["state"] == "pending"
    assert f.parent_proposal.questions[0].resolution_or_null is None
    f.source_review.rank_coverage_decisions[0].disposition = "reject"
    with pytest.raises(ValueError):
        qualify_host_rank_discharge(request_for(f), **vars(f))


@pytest.mark.parametrize("changed", ["proposal", "page", "source", "cast", "reconciliation"])
def test_host_context_cannot_drift_between_admission_and_finalizer(tmp_path, changed):
    f = settlement_fixture(tmp_path)
    token = qualify_host_rank_discharge(request_for(f), **vars(f))
    if changed == "proposal":
        token.successor_proposal_payload["coverage"][0]["reason"] += " Different promise."
    elif changed == "page":
        token.original_context["page"].overview.text += " Changed old producer."
    elif changed == "source":
        f.library._records[f.delivery.delivered_evidence_ids[0]]["text"] += " Changed original."
    elif changed == "cast":
        f.entries.cast.actors[0].proposal.roles[0].reason += " Changed role."
    else:
        token.reconciliation.successor_coverage_reason += " Changed reconciliation."
    with pytest.raises(ValueError):
        validate_host_rank_discharge(token, proposal_payload=token.successor_proposal_payload,
            basis=f.basis, entries=f.entries, library=f.library)


def test_partial_host_discharge_preserves_unrequested_pending_work(tmp_path):
    f = settlement_fixture(tmp_path, two_pending=True)
    first, second = f.entries.cast.pending_rank_coverage
    f.source_review.rank_coverage_decisions = f.source_review.rank_coverage_decisions[:1]
    token = qualify_host_rank_discharge(request_for(f, discharge=[first.row_key]), **vars(f))
    rows = validate_host_rank_discharge(token, proposal_payload=token.successor_proposal_payload,
        basis=f.basis, entries=f.entries, library=f.library)
    assert [(row.row_key, row.state) for row in rows] == [(first.row_key, "discharged"), (second.row_key, "pending")]
