from copy import deepcopy

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_entries import basic, owner_request

from pipeline.research.guide_entry_proposals import (
    EntryCorrectionAdapter,
    EntryCorrectionProposal,
    current_story_baseline,
    validate_entry_question_updates,
)
from pipeline.research.guide_stories import StoryDecisionPayload
from pipeline.research.models import Question
from pipeline.research.runtime import digest


def setup_adapter(tmp_path, correction, *, questions=()):
    _, _, basis, before = basic(tmp_path)
    prior = before.story_decisions
    if questions:
        prior = prior.model_copy(update={"source_gaps": list(questions)})
    group = prior.groups[0]
    request = owner_request(correction, before, page=basis.metadata.id,
        affected=[group.entries[0].route_key], allowed=[(group.key, "entries"),
            (group.key, "member_quest_keys"), (basis.metadata.id, "questions")])
    return EntryCorrectionAdapter(baseline=prior, request=request), request, prior


def proposal(adapter, **changes):
    raw = {"decision_context_sha256": adapter.context_sha256,
        "base_revision_sha256": digest(adapter.initial_state()), "entry_replacements": [],
        "entry_additions": [], "group_updates": [], "omissions_or_null": None, "question_updates": []}
    return EntryCorrectionProposal.model_validate({**raw, **changes})


def test_replace_only_owned_entry_retains_every_other_record(tmp_path, correction):
    adapter, request, prior = setup_adapter(tmp_path, correction)
    group, old = prior.groups[0], prior.groups[0].entries[0]
    updated = old.model_copy(update={"reason": "Corrected proof-based entry explanation"})
    wire = proposal(adapter, entry_replacements=[{"group_key": group.key, "route_key": old.route_key,
        "expected_entry_sha256": digest(old.model_dump(mode="json")), "entry": updated}])
    original = adapter.initial_state()
    assembled = adapter.assemble(adapter.apply(original, wire))
    expected = prior.model_dump(mode="json")
    expected["groups"][0]["entries"][0] = updated.model_dump(mode="json")
    assert assembled == expected
    assert original == adapter.initial_state()
    from pipeline.research.guide_correction_entries import validate_entry_partition_change
    _, _, _, before = basic(tmp_path / "second")
    validate_entry_partition_change(before, StoryDecisionPayload.model_validate(assembled),
        request=request, quests=before.quests)


@pytest.mark.parametrize("defect", ["stale", "duplicate", "unlisted", "rename", "unauthorized_group"])
def test_bad_route_batch_does_not_mutate_any_state(tmp_path, correction, defect):
    adapter, _, prior = setup_adapter(tmp_path, correction)
    group, old = prior.groups[0], prior.groups[0].entries[0]
    row = {"group_key": group.key, "route_key": old.route_key,
        "expected_entry_sha256": digest(old.model_dump(mode="json")), "entry": old.model_dump(mode="json")}
    if defect == "stale":
        row["expected_entry_sha256"] = "0" * 64
    elif defect == "unlisted":
        row["entry"]["quest_key"] = "foreign-quest"
        adapter._request = adapter._request.model_copy(update={"affected_keys": ("another-route",)})
    elif defect == "rename":
        row["entry"]["route_key"] = "new-route"
    elif defect == "unauthorized_group":
        row["group_key"] = "foreign-group"
    rows = [row, deepcopy(row)] if defect == "duplicate" else [row]
    state = adapter.initial_state()
    with pytest.raises(ValueError):
        adapter.apply(state, proposal(adapter, entry_replacements=rows))
    assert state == adapter.initial_state()


def a_question():
    return Question(key="initial-offer", question="Where does the account begin?", affected_keys=["zone-fixture"],
        material=True, next_discriminating_source_or_null="Offer original", status="open",
        evidence_ids=["original-old"], resolution_or_null=None)


def test_source_followup_assessment_is_not_overwritten_by_stale_story_gap(tmp_path, correction):
    old = a_question()
    adapter, request, prior = setup_adapter(tmp_path, correction, questions=[old])
    later = old.model_copy(update={"status": "resolved", "evidence_ids": ["original-old", "original-new"],
        "resolution_or_null": "The delivered offer proves the initial contact."})
    baseline = current_story_baseline(prior, [later], request=request)
    assert baseline.source_gaps == [later]
    assert prior.source_gaps == [old]
    restricted = request.model_copy(update={"allowed_mutations": tuple(
        row for row in request.allowed_mutations if row.field_name != "questions")})
    with pytest.raises(ValueError, match="authority"):
        current_story_baseline(prior, [later], request=restricted)


@pytest.mark.parametrize("defect", ["stale", "text", "evidence", "scope", "material"])
def test_question_updates_preserve_identity_and_original_evidence(tmp_path, correction, defect):
    old = a_question()
    adapter, _, _ = setup_adapter(tmp_path, correction, questions=[old])
    updated = old.model_dump(mode="json")
    revision = digest(updated)
    if defect == "stale":
        revision = "0" * 64
    elif defect == "text":
        updated["question"] = "A different issue"
    elif defect == "evidence":
        updated["evidence_ids"] = []
    elif defect == "scope":
        updated["affected_keys"] = ["another-target"]
    elif defect == "material":
        updated["material"] = False
    state = adapter.initial_state()
    with pytest.raises(ValueError):
        adapter.apply(state, proposal(adapter, question_updates=[{
            "expected_question_sha256": revision, "question": updated}]))
    assert state == adapter.initial_state()


def test_question_disposition_is_provisional_until_complete_source_validation(tmp_path, correction):
    old = a_question()
    adapter, _, prior = setup_adapter(tmp_path, correction, questions=[old])
    updated = old.model_copy(update={"status": "resolved", "evidence_ids": [*old.evidence_ids, "undelivered"],
        "resolution_or_null": "A proposed answer still needs full source validation."})
    state = adapter.apply(adapter.initial_state(), proposal(adapter, question_updates=[{
        "expected_question_sha256": digest(old.model_dump(mode="json")), "question": updated}]))
    full = StoryDecisionPayload.model_validate(adapter.assemble(state))
    assert full.source_gaps == [updated]
    # Assembly itself cannot grant this invented evidence to the owning phase.
    from pipeline.research.models import validate_evidence_references
    from pipeline.research.packets import referenced_evidence
    delivered = referenced_evidence(full) - {"undelivered"}
    with pytest.raises(ValueError, match="undelivered"):
        validate_evidence_references(full, delivered)
    assert prior.source_gaps == [old]


def scoped_questions(tmp_path, correction):
    questions = [a_question().model_copy(update={"key": key}) for key in (
        "invitation-map-targets", "hearthglen-invitation-access", "derrington-bulwark-start", "del-gahrron-hearthglen-start")]
    _, request, prior = setup_adapter(tmp_path, correction, questions=questions)
    request = request.model_copy(update={"affected_keys": (*request.affected_keys, *(q.key for q in questions[:3])),
        "question_revisions": {q.key: digest(q.model_dump(mode="json")) for q in questions}})
    return questions, request, prior


def test_exact_three_question_commands_allowed_and_protected_question_rejected(tmp_path, correction):
    from pipeline.research.proposals import ProposalSession

    questions, request, prior = scoped_questions(tmp_path, correction)
    adapter = EntryCorrectionAdapter(baseline=prior, request=request)
    rows = [{"expected_question_sha256": digest(q.model_dump(mode="json")),
        "question": q.model_copy(update={"status": "resolved", "resolution_or_null": "Exact delivered proof supports this assessment."})}
        for q in questions]
    session = ProposalSession(adapter, StoryDecisionPayload)
    result = session.apply(proposal(adapter, question_updates=rows[:3]).model_dump(mode="json"),
        operation_id="unit-command-1", call_id="allowed")
    assert [q.status for q in result.source_gaps] == ["resolved", "resolved", "resolved", "open"]
    validate_entry_question_updates(result.source_gaps, request=request)
    with pytest.raises(ValueError, match="outside_scope:del-gahrron"):
        ProposalSession(adapter, StoryDecisionPayload).apply(proposal(adapter, question_updates=[rows[3]]).model_dump(mode="json"),
            operation_id="unit-command-2", call_id="protected")
    with pytest.raises(ValueError, match="outside_scope:del-gahrron"):
        current_story_baseline(prior, [*questions[:3], rows[3]["question"]], request=request)


def test_protected_retained_current_version_normalizes_older_story_but_no_new_change(tmp_path, correction):
    from dataclasses import replace

    from pipeline.research.guide_correction_entries import validate_entry_partition_change

    questions, request, prior = scoped_questions(tmp_path, correction)
    retained = questions[-1].model_copy(update={"status": "resolved", "resolution_or_null": "Already qualified retained assessment."})
    request = request.model_copy(update={"question_revisions": {
        **request.question_revisions, retained.key: digest(retained.model_dump(mode="json"))}})
    current = [*questions[:3], retained]
    baseline = current_story_baseline(prior, current, request=request)
    assert baseline.source_gaps[-1] == retained and prior.source_gaps[-1] == questions[-1]
    _, quests, _, before = basic(tmp_path / "partition")
    before = replace(before, story_decisions=prior, source_questions=tuple(current))
    validate_entry_partition_change(before, baseline, request=request, quests=quests)
    changed = retained.model_copy(update={"resolution_or_null": "A new outside-scope interpretation."})
    with pytest.raises(ValueError, match="outside_scope:del-gahrron"):
        current_story_baseline(prior, [*current[:3], changed], request=request)
    with pytest.raises(ValueError, match="outside_scope:del-gahrron"):
        validate_entry_partition_change(before, baseline.model_copy(update={"source_gaps": [*current[:3], changed]}),
            request=request, quests=quests)


def test_no_named_question_keys_preserves_legacy_wire_and_assessment_behavior(tmp_path, correction):
    import json

    from pipeline.research.proposals import ProposalSession

    old = a_question()
    _, request, prior = setup_adapter(tmp_path, correction, questions=[old])
    request = request.model_copy(update={"question_revisions": {old.key: digest(old.model_dump(mode="json"))},
        "affected_keys": (*request.affected_keys, request.page_id, prior.groups[0].key)})
    raw, before_hash = request.model_dump_json(), digest(request.model_dump(mode="json"))
    updated = old.model_copy(update={"status": "resolved", "resolution_or_null": "Lawful historical broad assessment."})
    adapter = EntryCorrectionAdapter(baseline=prior, request=request)
    wire = proposal(adapter, question_updates=[{"expected_question_sha256": digest(old.model_dump(mode="json")), "question": updated}])
    assert StoryDecisionPayload.model_validate(adapter.assemble(adapter.apply(adapter.initial_state(), wire))).source_gaps == [updated]
    assert current_story_baseline(prior, [updated], request=request).source_gaps == [updated]
    from pipeline.research.guide_correction_contracts import parse_correction_request_json
    assert digest(parse_correction_request_json(raw).model_dump(mode="json")) == before_hash
    assert request.model_dump_json() == raw
    session = ProposalSession(adapter, StoryDecisionPayload)
    assembled = session.apply(wire.model_dump(mode="json"), operation_id="historical-unit-command", call_id="legacy")
    history = [{"type": "function_call", "call_id": "legacy", "name": "submit_story_decisions",
        "arguments": json.dumps(wire.model_dump(mode="json"))}]
    replay = ProposalSession(EntryCorrectionAdapter(baseline=prior, request=request), StoryDecisionPayload)
    replay.verify_completed(session.audit(), history, terminal="submit_story_decisions", payload=assembled.model_dump(mode="json"))
    assert replay.audit() == session.audit()
