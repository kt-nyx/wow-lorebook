"""An existing selector question is distinct from an entry-source assessment."""
from types import SimpleNamespace

import pytest

from pipeline.research.guide_entries import SelectionProposal
from pipeline.research.guide_selection_proposals import (
    SelectionContinuationAdapter,
    selector_question_scope,
)
from pipeline.research.models import Question
from pipeline.research.proposals import ProposalSession
from pipeline.research.runtime import digest


def fixture():
    question = Question(key="exact-marker", question="Which original proves this precise marker?",
        affected_keys=["capital-route"], material=True, status="open", evidence_ids=["ev-original"],
        next_discriminating_source_or_null="Read the retained Start record", resolution_or_null=None)
    prior = SelectionProposal(landmarks=[], characters=[], questions=[question], coverage=[dict(
        section="story_invitations", complete=False, evidence_ids=["ev-original"], reason="Exact marker proof pending")])
    entries = SimpleNamespace(source_questions=[], map_resolutions={"capital-route":SimpleNamespace(status="resolved")})
    scope = selector_question_scope(prior, entries)
    adapter = SelectionContinuationAdapter(baseline=prior, prior_entry_questions=[], current_entry_questions=[],
        editable_sections=scope.coverage_revisions, authority_context={"reviewed_scope":scope.model_dump(mode="json")},
        reconciliation_scope=scope)
    session = ProposalSession(adapter, SelectionProposal)
    resolved = question.model_copy(update={"status":"resolved", "evidence_ids":["ev-original","ev-start"],
        "resolution_or_null":"The exact publisher Start record supports this marker; nearby NPC positions are not substituted.",
        "next_discriminating_source_or_null":None})
    wire = dict(decision_context_sha256=adapter.context_sha256, base_revision_sha256=digest(session.state),
        question_updates=[], selector_question_updates=[dict(expected_question_sha256=digest(question.model_dump(mode="json")),
            question=resolved.model_dump(mode="json"))], coverage_updates=[dict(expected_coverage_sha256=scope.coverage_revisions["story_invitations"],
            coverage={**prior.coverage[0].model_dump(mode="json"),"complete":True,"evidence_ids":["ev-original","ev-start"]})])
    return entries, prior, scope, session, wire


def test_exact_selector_update_preserves_question_history_and_requires_delivered_proof():
    _, prior, _, session, wire = fixture()
    result = session.apply(wire, operation_id="native-selector", call_id="call")
    assert result.landmarks == prior.landmarks and result.characters == prior.characters
    assert result.questions[0].question == prior.questions[0].question
    assert result.questions[0].material and result.questions[0].affected_keys == prior.questions[0].affected_keys
    session.adapter.validate_assembled_references(result,{"ev-original","ev-start"},{"capital-route"})
    with pytest.raises(ValueError,match="Unknown evidence IDs"):
        session.adapter.validate_assembled_references(result,{"ev-original"},{"capital-route"})


@pytest.mark.parametrize("change",["source-owned","unresolved-map","foreign-route"])
def test_scope_proposal_never_reclassifies_source_questions_or_unresolved_map(change):
    entries, prior, _, _, _ = fixture()
    if change == "source-owned":
        entries.source_questions = prior.questions
    elif change == "unresolved-map":
        entries.map_resolutions["capital-route"].status = "gap"
    else:
        prior.questions[0].affected_keys.append("unrelated-source-duty")
    assert selector_question_scope(prior, entries) is None


@pytest.mark.parametrize("change",["hash","materiality","question-text","lost-evidence","source-update-field"])
def test_selector_return_refuses_scope_or_historical_question_mutation(change):
    _, _, _, session, wire = fixture()
    row = wire["selector_question_updates"][0]
    if change == "hash":
        row["expected_question_sha256"] = "0"*64
    elif change == "materiality":
        row["question"]["material"] = False
    elif change == "question-text":
        row["question"]["question"] = "A different question"
    elif change == "lost-evidence":
        row["question"]["evidence_ids"] = ["ev-start"]
    else:
        wire["question_updates"] = [dict(expected_selection_question_sha256=row["expected_question_sha256"],
            expected_entry_question_sha256=row["expected_question_sha256"], question=row["question"])]
        wire["selector_question_updates"] = []
    with pytest.raises(ValueError):
        session.apply(wire,operation_id="native-selector",call_id="call")
    assert not session.commands


def test_unchanged_native_question_stays_open_even_when_map_status_resolved():
    _, prior, _, session, wire = fixture()
    wire["selector_question_updates"][0]["question"] = prior.questions[0].model_dump(mode="json")
    result = session.apply(wire,operation_id="native-selector",call_id="call")
    assert result.questions[0].status == "open" and result.questions[0].material
