from copy import deepcopy

import pytest

from pipeline.research.guide_entries import SelectionProposal
from pipeline.research.guide_selection_proposals import (
    SelectionContinuationAdapter,
    selection_reuse_sections,
    selection_source_question_updates,
)
from pipeline.research.models import Question
from pipeline.research.proposals import ProposalSession
from pipeline.research.runtime import digest


def question(key, evidence, reason="Earlier assessment"):
    return Question(key=key, question="What supports " + key + "?", affected_keys=["zone-grove"],
        material=True, status="open", evidence_ids=evidence,
        next_discriminating_source_or_null="Read the original condition", resolution_or_null=reason)


def setup():
    entry = question("map-start", ["ev-original"])
    selected = question("map-start", ["ev-original", "ev-selection"])
    successor = question("map-start", ["ev-original", "ev-entry"], "New owner retained a precise map gap")
    protected = question("landmarks", ["ev-protected"])
    baseline = SelectionProposal(landmarks=[], characters=[], questions=[selected, protected],
        coverage=[dict(section=section, complete=False, evidence_ids=["ev-coverage"], reason="A map is missing")
                  for section in ("landmarks", "story_invitations")])
    adapter = SelectionContinuationAdapter(baseline=baseline, prior_entry_questions=[entry, protected],
        current_entry_questions=[successor, protected], editable_sections=[], authority_context={"sealed": "a" * 64})
    return adapter, baseline, successor


def command(session, successor):
    prior = session.state["proposal"]["questions"][0]
    assessed = successor.model_copy(update={"evidence_ids": ["ev-original", "ev-selection", "ev-entry"],
        "resolution_or_null": "Both source versions support the start identity; its precise map remains unknown."})
    return {"decision_context_sha256": session.adapter.context_sha256,
        "base_revision_sha256": digest(session.state), "question_updates": [{
            "expected_selection_question_sha256": digest(prior),
            "expected_entry_question_sha256": digest(successor.model_dump(mode="json")),
            "question": assessed.model_dump(mode="json")}], "coverage_updates": []}


def test_two_owner_question_fork_keeps_protected_records_and_requires_current_proof():
    adapter, baseline, successor = setup()
    session = ProposalSession(adapter, SelectionProposal)
    payload = session.apply(command(session, successor), operation_id="op-1", call_id="call-1")
    assert payload.questions[1] == baseline.questions[1]
    assert payload.coverage == baseline.coverage
    assert set(payload.questions[0].evidence_ids) == {"ev-original", "ev-selection", "ev-entry"}
    adapter.validate_assembled_references(payload, {"ev-original", "ev-selection", "ev-entry"}, {"zone-grove"})
    # The protected assessment's source may stay inherited; the current owned
    # question cannot borrow a missing proof ID from that inheritance.
    with pytest.raises(ValueError, match="Unknown evidence IDs"):
        adapter.validate_assembled_references(payload, {"ev-original", "ev-entry"}, {"zone-grove"})


@pytest.mark.parametrize("lost", ["ev-selection", "ev-entry"])
def test_neither_question_lineage_can_be_lost(lost):
    adapter, _, successor = setup()
    session = ProposalSession(adapter, SelectionProposal)
    wire = command(session, successor)
    wire["question_updates"][0]["question"]["evidence_ids"].remove(lost)
    with pytest.raises(ValueError, match="original evidence"):
        session.apply(wire, operation_id="op-1", call_id="call-1")
    assert not session.commands


def test_stale_or_out_of_scope_update_is_atomic():
    adapter, _, successor = setup()
    session = ProposalSession(adapter, SelectionProposal)
    before = deepcopy(session.state)
    wire = command(session, successor)
    wire["question_updates"][0]["expected_entry_question_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="predecessor changed"):
        session.apply(wire, operation_id="op-1", call_id="call-1")
    assert session.state == before
    wire = command(session, successor)
    wire["question_updates"][0]["question"]["key"] = "landmarks"
    with pytest.raises(ValueError, match="outside its owned scope"):
        session.apply(wire, operation_id="op-1", call_id="call-1")


@pytest.mark.parametrize("latest_status", ["resolved", "source_unavailable"])
def test_advanced_source_disposition_cannot_be_replaced_by_old_selection(latest_status):
    previous = question("map-start", ["ev-original"])
    latest = previous.model_copy(update={"status": latest_status,
        "resolution_or_null": "The new source owner assessed this issue.",
        "next_discriminating_source_or_null": None})
    baseline = SelectionProposal(landmarks=[], characters=[], questions=[previous], coverage=[])
    adapter = SelectionContinuationAdapter(baseline=baseline, prior_entry_questions=[previous],
        current_entry_questions=[latest], editable_sections=[], authority_context={"sealed": "a" * 64})
    session = ProposalSession(adapter, SelectionProposal)
    wire = {"decision_context_sha256": adapter.context_sha256, "base_revision_sha256": digest(session.state),
        "question_updates": [{"expected_selection_question_sha256": digest(previous.model_dump(mode="json")),
            "expected_entry_question_sha256": digest(latest.model_dump(mode="json")),
            "question": previous.model_dump(mode="json")}], "coverage_updates": [], "reconsideration_requests": []}
    with pytest.raises(ValueError, match="map-start.*latest accepted source-owner status.*source-owner reconsideration"):
        session.apply(wire, operation_id="op-1", call_id="call-1")
    wire["question_updates"][0]["question"] = latest.model_dump(mode="json")
    accepted = session.apply(wire, operation_id="op-2", call_id="call-2")
    assert accepted.questions == [latest]


def test_unchanged_entry_does_not_override_a_newer_selection_resolution():
    entry = question("map-start", ["ev-original"])
    selected = entry.model_copy(update={"status": "resolved", "next_discriminating_source_or_null": None,
        "resolution_or_null": "The later selection supplied its original-backed assessment."})
    assert selection_source_question_updates([entry], [entry], [selected]) == {}
    baseline = SelectionProposal(landmarks=[], characters=[], questions=[selected], coverage=[])
    adapter = SelectionContinuationAdapter(baseline=baseline, prior_entry_questions=[entry],
        current_entry_questions=[entry], editable_sections=[], authority_context={"sealed": "a" * 64})
    assert not adapter.source_question_updates and not adapter.editable_questions
    assert adapter.assemble(adapter.initial_state())["questions"] == [selected.model_dump(mode="json")]


def test_assembled_payload_cannot_change_unaffected_assessment_or_coverage():
    adapter, _, successor = setup()
    session = ProposalSession(adapter, SelectionProposal)
    payload = session.apply(command(session, successor), operation_id="op-1", call_id="call-1")
    offered = {"ev-original", "ev-selection", "ev-entry"}
    altered = payload.model_copy(deep=True)
    altered.questions[1].resolution_or_null = "Invented later assessment"
    with pytest.raises(ValueError, match="protected assessment"):
        adapter.validate_assembled_references(altered, offered, {"zone-grove"})
    altered = payload.model_copy(deep=True)
    altered.coverage[0].reason = "Changed an unrelated section"
    with pytest.raises(ValueError, match="protected coverage"):
        adapter.validate_assembled_references(altered, offered, {"zone-grove"})


def test_structural_story_change_opens_coverage_but_candidate_change_requires_new_owner():
    old = {"candidate_inventory": {"id": "site"}, "opening": "frozen", "story_cards": ["first"],
           "maps": {"first": "qualified"}, "story_groups": ["account"]}
    new = deepcopy(old)
    assert selection_reuse_sections(old, new) == frozenset()
    new["story_cards"].append("second")
    assert selection_reuse_sections(old, new) == frozenset({"story_invitations"})
    new["candidate_inventory"]["id"] = "another-site"
    assert selection_reuse_sections(old, new) is None


@pytest.mark.parametrize("field", ["identity_anchor_quest_key", "significance", "themes", "member_quest_keys", "joins"])
def test_story_semantic_changes_cannot_hide_behind_invitation_coverage(field):
    group = {"key": "account", "identity_anchor_quest_key": "quest-first", "significance": "major",
             "themes": ["defense"], "member_quest_keys": ["quest-first"], "joins": [],
             "entries": [], "evidence_ids": ["proof"], "gaps": []}
    old = {"candidate_inventory": "same", "story_groups": [group], "story_cards": [], "maps": {}}
    new = deepcopy(old)
    new["story_groups"][0][field] = "changed"
    assert selection_reuse_sections(old, new) is None
    new = deepcopy(old)
    new["story_groups"][0]["entries"].append({"quest": "quest-first"})
    assert selection_reuse_sections(old, new) == frozenset({"story_invitations"})


def test_reconsideration_is_monotonic_and_does_not_require_completed_question_updates():
    from pipeline.research.proposals import ProposalReconsiderationRequired

    adapter, _, _ = setup()
    session = ProposalSession(adapter, SelectionProposal)
    wire = {"decision_context_sha256": adapter.context_sha256, "base_revision_sha256": digest(session.state),
        "question_updates": [], "coverage_updates": [], "reconsideration_requests": [{"target_kind": "section",
            "target_key": "landmarks", "reason": "A newly delivered original contradicts a locked choice.",
            "evidence_ids": ["ev-new-conflict"]}]}
    payload = session.apply(wire, operation_id="op-1", call_id="call-1")
    with pytest.raises(ProposalReconsiderationRequired):
        adapter.validate_assembled_references(payload, {"ev-new-conflict"}, {"zone-grove"})
    wire.update(base_revision_sha256=digest(session.state), reconsideration_requests=[])
    payload = session.apply(wire, operation_id="op-2", call_id="call-2")
    assert len(session.state["reconsideration_requests"]) == 1
    with pytest.raises(ProposalReconsiderationRequired):
        adapter.validate_assembled_references(payload, {"ev-new-conflict"}, {"zone-grove"})


@pytest.mark.parametrize("blocked", [False, True])
def test_real_selection_adapter_uses_current_native_prefix_and_preserves_locked_authority(tmp_path, blocked):
    import json

    import httpx
    from test_research_stage import _client, _sources

    from pipeline.research.guide_delivery import phase_original_ids
    from pipeline.research.runtime import ResearchRuntimeError
    from pipeline.research.stage import ResearchConfiguration, _prepare

    calls = []
    adapter = None
    ids = []

    def provider(request):
        body = json.loads(request.content)
        calls.append(body)
        protocol = (json.loads(body["input"][0]["content"])["proposal_protocol"] if len(calls) == 1 else
                    json.loads(body["input"][-1]["output"])["proposal_protocol"])
        owned = protocol["selection_questions"][0]
        value = deepcopy(owned["current_entry"])
        value["evidence_ids"] = ids[:3] if len(calls) > 1 else [*ids[:3], ids[3]]
        value["resolution_or_null"] = "Both originals preserve the same unresolved physical destination."
        wire = {key: protocol[key] for key in ("decision_context_sha256", "base_revision_sha256")}
        wire.update(question_updates=[{"expected_selection_question_sha256": owned["expected_selection_question_sha256"],
            "expected_entry_question_sha256": owned["expected_entry_question_sha256"], "question": value}],
            coverage_updates=[], reconsideration_requests=[])
        if blocked:
            wire.update(question_updates=[], reconsideration_requests=[{"target_kind": "section", "target_key": "landmarks",
                "reason": "This delivered source requires reconsidering the protected section.", "evidence_ids": [ids[0]]}])
        return httpx.Response(200, json={"id": str(len(calls)), "status": "completed", "output": [{
            "type": "function_call", "name": "submit_guide_selection", "call_id": "call-" + str(len(calls)),
            "arguments": json.dumps(wire)}], "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(_sources(tmp_path / "sources"), tmp_path / "run", client, ledger, "selection-delta",
        ResearchConfiguration(publication_format="guide-v2"), False)
    try:
        rows = [run.library.read(document)["units"][0] for document in run.library.documents][:4]
        assert len(rows) == 4
        ids = [row["evidence_id"] for row in rows]
        earlier = question("map-start", ids[:1])
        selected = question("map-start", ids[:2])
        successor = question("map-start", [ids[0], ids[2]], "Updated entry assessment")
        protected = question("landmarks", [ids[3]])
        baseline = SelectionProposal(landmarks=[], characters=[], questions=[selected, protected], coverage=[
            dict(section=section, complete=False, evidence_ids=[ids[3]], reason="A known gap remains")
            for section in ("landmarks", "story_invitations")])
        adapter = SelectionContinuationAdapter(baseline=baseline, prior_entry_questions=[earlier, protected],
            current_entry_questions=[successor, protected], editable_sections=[], authority_context={"sealed": "a" * 64})
        packet = {"subject": {"id": "zone-grove"}, "prior_source_questions": [successor.model_dump(mode="json")], "source_records": [
            {key: value for key, value in row.items() if key != "pointer"} for row in rows[:3]]}

        def phase():
            return run.phase("zone-grove", "selection-delta", "zone-grove-research", SelectionProposal,
                "Reconcile the owned assessments only.", packet, terminal="submit_guide_selection", max_turns=3,
                source_tools=False, proposal_adapter=adapter)

        if blocked:
            with pytest.raises(ResearchRuntimeError, match="paused_reconsideration"):
                phase()
            assert len(calls) == 1
            saved = json.loads((run.directory / "editorial/zone-grove/selection-delta-failed.json").read_bytes())
            assert saved["proposal_audit"]["state"]["reconsideration_requests"]
        else:
            result = phase()
            assert result.payload.questions[1] == protected
            assert result.payload.coverage == baseline.coverage
            assert phase_original_ids(result) == set(ids[:3])
            assert phase().payload == result.payload and len(calls) == 2
    finally:
        run.sources.close()
