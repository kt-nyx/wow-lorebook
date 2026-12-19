"""Typed source-question links and selected public meaning in new plans only."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_public_selection import frozen, inputs

from pipeline.research.guide_authoring import (
    GuideSelection,
    PlanProposal,
    PlanProposalV2,
    PlanSourceGapRequest,
    PreparedGuidePlanV2,
    decode_plan_proposal,
    decode_prepared_guide_plan,
    finalize_guide_plan,
    plan_phase,
)
from pipeline.research.guide_public_selection import (
    PublicOwnerDependency,
    build_public_selection_assignment,
)
from pipeline.research.guide_question_dependencies import OwnerQuestionRef, PlanQuestionDependency
from pipeline.research.models import Question
from pipeline.research.runtime import digest


def case(tmp_path, *, unknown=False):
    f = inputs(tmp_path)
    if unknown:
        question = Question(key="guild-founder", question="Who founded the guild?", affected_keys=["guild-origin"],
            material=True, status="open", evidence_ids=[f.eid], next_discriminating_source_or_null=None, resolution_or_null=None)
        brief = f.basis.brief.model_copy(update={"open_questions": [question]}, deep=True)
        f.basis = replace(f.basis, brief=brief, research=f.basis.research.model_copy(update={"brief": brief}, deep=True))
        f.assignment = build_public_selection_assignment(f.basis, library=f.library,
            source_owner_sha256="a" * 64, entry_owner_sha256="b" * 64, functional_obligations=f.functional)
    _, effective, _ = frozen(f)
    selection = GuideSelection(page_id=f.basis.metadata.id, name=f.basis.metadata.name, wiki_url=f.basis.metadata.wiki_url,
        parent_zone_id=f.basis.metadata.parent_zone_id, landmarks=[], characters=[], story_invitations=[],
        inventory_complete=True, inventory_gaps=[])
    dependencies = [PlanQuestionDependency(key="source-origin", question_ref=OwnerQuestionRef(owner=row.owner,
        key=row.question.key, question_sha256=digest(row.question.model_dump(mode="json"))),
        dependent_keys=tuple(row.question.affected_keys)) for row in effective.remaining_dependencies]
    proposal = PlanProposalV2(main_story="Explain the guild's supported origin.", chapters=[{
        "id": "origin", "purpose": "The quarry's closure shaped the guild.", "developments": ["Displaced masons founded it."],
        "introductions": [], "transition_to_next": None, "account_keys": sorted(effective.history_account_keys),
        "evidence_ids": [f.eid]}], question_dependencies=dependencies)
    questions = {(row.owner, row.question.key): row.question for row in effective.remaining_dependencies}
    kwargs = dict(selection=selection, depiction_key=f.basis.inventory.depiction_key, library=f.library,
        offered_evidence_ids=f.basis.offered_evidence_ids, required_account_keys=["bell-repair"],
        allowed_account_keys=["bell-repair"], effective_public_obligations=effective,
        origin_questions=questions, current_questions=questions)
    return f, effective, proposal, kwargs


def test_new_single_chapter_plan_uses_selected_meaning_without_extra_justification(tmp_path):
    f, effective, proposal, kwargs = case(tmp_path)
    prepared = finalize_guide_plan(proposal, **kwargs)
    assert isinstance(prepared, PreparedGuidePlanV2) and not prepared.gaps
    assert prepared.effective_public_selection_sha256 == effective.selection_sha256
    assert len(prepared.plan.chapters) == 1 and not prepared.single_chapter_sources
    assert "bell-repair" not in proposal.chapters[0].account_keys
    assert decode_plan_proposal(proposal.model_dump(mode="json")) == proposal
    assert decode_prepared_guide_plan(prepared.model_dump(mode="json")) == prepared
    legacy = PlanProposal(main_story=proposal.main_story, chapters=proposal.chapters, unresolved_questions=[])
    legacy_kwargs = {key: value for key, value in kwargs.items()
        if key not in {"effective_public_obligations", "origin_questions", "current_questions"}}
    legacy_kwargs.update(required_account_keys=effective.history_account_keys, allowed_account_keys=effective.allowed_account_keys)
    old = finalize_guide_plan(legacy, **legacy_kwargs)
    assert any("source-backed justification" in gap for gap in old.gaps)
    assert "schema_version" not in old.model_dump(mode="json")
    assert decode_plan_proposal(legacy.model_dump(mode="json")) == legacy
    assert decode_prepared_guide_plan(old.model_dump(mode="json")) == old


def test_exact_answer_releases_linked_plan_blocker_and_retains_original_audit(tmp_path):
    _, _, proposal, kwargs = case(tmp_path, unknown=True)
    original = next(iter(kwargs["origin_questions"].values()))
    before = original.model_dump(mode="json")
    pending = finalize_guide_plan(proposal, **kwargs)
    assert pending.remaining_question_dependencies == proposal.question_dependencies
    assert any("guild-founder" in gap for gap in pending.gaps)
    answered = original.model_copy(update={"status": "resolved", "resolution_or_null": "The source establishes the masons as founders."})
    kwargs["current_questions"] = {("basis", original.key): answered}
    accepted = finalize_guide_plan(proposal, **kwargs)
    assert not accepted.remaining_question_dependencies and not accepted.gaps
    assert accepted.question_dependencies == proposal.question_dependencies
    assert original.model_dump(mode="json") == before


@pytest.mark.parametrize("fault", ["missing", "owner", "hash", "optional", "missing-map", "no-effective", "unknown-version"])
def test_new_dependencies_cannot_be_silently_removed_or_rebound(tmp_path, fault):
    _, _, proposal, kwargs = case(tmp_path, unknown=True)
    if fault == "missing":
        proposal.question_dependencies = []
    elif fault in {"owner", "hash"}:
        setattr(proposal.question_dependencies[0].question_ref,
            "owner" if fault == "owner" else "question_sha256", "entries" if fault == "owner" else "0" * 64)
    elif fault == "optional":
        q = next(iter(kwargs["current_questions"].values())).model_copy(update={"material": False})
        kwargs["current_questions"] = {("basis", q.key): q}
    elif fault == "missing-map":
        kwargs["origin_questions"] = {}
    elif fault == "no-effective":
        kwargs["effective_public_obligations"] = None
    else:
        raw = proposal.model_dump(mode="json")
        raw["schema_version"] = "guide_plan_proposal.future"
        with pytest.raises(ValueError):
            decode_plan_proposal(raw)
        return
    with pytest.raises(ValueError):
        finalize_guide_plan(proposal, **kwargs)


def test_boundary_omission_and_negative_constraints_survive_typed_question_resolution(tmp_path):
    f, effective, proposal, kwargs = case(tmp_path)
    q = Question(key="independent-cause", question="Is the opening's causal basis established?", affected_keys=[f.basis.metadata.id],
        material=True, status="open", evidence_ids=[f.eid], next_discriminating_source_or_null=None, resolution_or_null=None)
    effective = replace(effective, remaining_dependencies=(PublicOwnerDependency(owner="boundary", question=q),))
    kwargs["effective_public_obligations"] = effective
    prepared = finalize_guide_plan(proposal, **kwargs)
    assert "Unresolved boundary question: independent-cause" in prepared.gaps
    assert effective.source_constraints == tuple([*f.basis.brief.constraints, *f.basis.boundary.constraints])


def test_actual_v2_planner_packet_receives_exact_refs_and_same_effective_view(tmp_path):
    _, effective, proposal, kwargs = case(tmp_path, unknown=True)
    packet = {"brief": {"old_maximum": "must explain every pin"}, "source_records": [], "public_selection_producers": {"retained": True}}
    before = deepcopy(packet)
    calls = []
    run = SimpleNamespace(save=lambda *_: None, phase=lambda *args, **kw: calls.append((args, kw)))
    plan_phase(run, selection=kwargs["selection"], depiction_key=kwargs["depiction_key"], packet=packet,
        max_turns=2, effective_public_obligations=effective, owner_questions=kwargs["current_questions"],
        origin_questions=kwargs["origin_questions"])
    args, _ = calls[0]
    assert args[3] is PlanProposalV2
    assert args[5]["brief"] == effective.public_brief.model_dump(mode="json")
    assert args[5]["effective_public_obligations"] == effective.packet()
    assert args[5]["owner_question_dependencies"][0]["question_ref"] == proposal.question_dependencies[0].question_ref.model_dump(mode="json")
    assert "unresolved_questions contains" not in args[4]
    assert packet == before


def test_genuinely_new_essential_source_gap_is_a_blocking_owner_request_not_a_fabricated_ref(tmp_path):
    f, _, proposal, kwargs = case(tmp_path)
    request = PlanSourceGapRequest(key="quarry-closure-cause", requested_owner="basis",
        question="Why did the quarry close?", affected_keys=["guild-origin"], evidence_ids=[f.eid],
        next_source_or_null="Original quarry closure account", reason="A necessary causal connection is not established.")
    proposal.source_gap_requests = [request]
    prepared = finalize_guide_plan(proposal, **kwargs)
    assert prepared.source_gap_requests == [request] and not prepared.question_dependencies
    assert prepared.gaps == ["New source question (basis/quarry-closure-cause): Why did the quarry close?"]
    assert decode_prepared_guide_plan(prepared.model_dump(mode="json")) == prepared
    proposal.source_gap_requests[0].evidence_ids = ["unread-source"]
    with pytest.raises(ValueError, match="not delivered"):
        finalize_guide_plan(proposal, **kwargs)
