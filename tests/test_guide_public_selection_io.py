"""Native public-selection producers and their current accepted owner binding."""
from __future__ import annotations

import json
from dataclasses import replace
from hashlib import sha256

import pytest
from test_codex_research_client import Runner
from test_guide_authoring_owner_binding import qualified_arguments
from test_guide_caption import saved_rows
from test_guide_descriptive import basis_inputs
from test_guide_entries import entries_for
from test_guide_entry_authoring_scope import qualified as qualified
from test_guide_entry_scope import scope as scope
from test_guide_question_scope import research, scoped_boundary

from pipeline.ai import codex_research_client as codex
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_authoring import GuideSelection, owner_question_maps
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_entries import SelectionProposal
from pipeline.research.guide_owner_inputs import _verified_owner_inputs
from pipeline.research.guide_public_selection import run_public_selection
from pipeline.research.guide_public_selection_io import (
    public_selection_assignment_from_owner,
    public_selection_context_from_owner,
    public_selection_producer_receipt,
    qualify_public_selection,
    qualify_public_selection_assignment,
    qualify_public_selection_review,
)
from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions
from pipeline.research.runtime import digest
from pipeline.research.stage import ResearchConfiguration, _prepare


def owner_for(basis, library):
    selection = GuideSelection(page_id=basis.metadata.id, name=basis.metadata.name, wiki_url=basis.metadata.wiki_url,
        parent_zone_id=basis.metadata.parent_zone_id, landmarks=[], characters=[], story_invitations=[],
        inventory_complete=True, inventory_gaps=[])
    proposal = SelectionProposal(landmarks=[], characters=[], coverage=[], questions=[])
    records = packet_original_records(basis.source_packet)
    return _verified_owner_inputs(basis=basis, entries=entries_for(basis), library=library, records=records,
        by_owner={"basis": set(records), "entries": set(records), "selection": set(records)},
        selection=selection, selection_proposal=proposal)


class NativePublicRunner(Runner):
    review_outcomes = ()

    def __call__(self, arguments, **kwargs):
        if "exec" in arguments:
            prompt = json.loads(kwargs["input"])
            packet = json.loads(prompt["conversation"][0]["content"])
            if "proposal" not in packet:
                decisions = [{"obligation_id": row["obligation_id"], "decision": "retain",
                    "public_meaning": {"statement": row["minimum_meaning"], "section": "present",
                        "necessary_context": [], "qualifications": row["required_qualifications"],
                        "evidence_ids": row["evidence_ids"]}, "evidence_ids": row["evidence_ids"],
                    "reason": "The institutional meaning explains this place."} for row in packet["obligations"]]
                self.action = {"name": "submit_public_selection", "arguments": {"decisions": decisions}}
            else:
                eid = packet["source_records"][0]["evidence_id"]
                self.action = {"name": "submit_public_selection_check", "arguments": {
                    "proposal_sha256": packet["proposal_sha256"], "decisions": [{"obligation_id": row["obligation_id"],
                        "source_supported": True, "opening_safe": True, "necessary_meaning_preserved": True,
                        "context_and_qualification_preserved": True, "evidence_ids": [eid],
                        "reason": "Independent original assessment."} for row in packet["proposal"]["decisions"]],
                    "no_missing_important_meaning": True, "source_authorities_compatible": True,
                    "findings": [], "evidence_ids": [eid], "disposition": "pass"}}
                if self.review_outcomes:
                    outcome, *rest = self.review_outcomes
                    self.review_outcomes = rest
                    if outcome != "pass":
                        self.action["arguments"].update(disposition=outcome, no_missing_important_meaning=False,
                            findings=["Clarify one supported material qualification."])
        return super().__call__(arguments, **kwargs)


def native_case(tmp_path, monkeypatch, *, outcomes=(), with_current_context=False):
    source = tmp_path / "source"
    source.mkdir()
    rows = saved_rows()
    (source / "source_snapshots.json").write_text(json.dumps(rows), encoding="utf-8")
    (source / "source_manifest.json").write_text(json.dumps([{key: row[key]
        for key in ("entity_id", "entity_type", "source_id", "url", "name")} for row in rows]), encoding="utf-8")
    executable = tmp_path / "codex.exe"
    executable.write_bytes(b"native public selection fixture")
    monkeypatch.setattr(codex, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    runner = NativePublicRunner()
    runner.review_outcomes = outcomes
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "public-selection-native", max_calls=20, max_tokens=2000000)
    client = codex.CodexResearchClient(ledger, executable=executable, runner=runner, input_counter=lambda _: 100)
    config = ResearchConfiguration(publication_format="guide-v2", author_variant="separate",
        codex_run_max_calls=20, codex_run_max_tokens=2000000)
    run = _prepare(source, tmp_path / "run", client, ledger, "native-public-selection", config, False)
    basis, _ = basis_inputs(run.library)
    owner = owner_for(basis, run.library)
    assignment = public_selection_assignment_from_owner(owner, basis=basis, selection=owner.selection, library=run.library)
    selected, effective, prefix = run_public_selection(run, assignment=assignment,
        current_selection_context=public_selection_context_from_owner(owner, selection=owner.selection)
            if with_current_context else None)
    receipt = public_selection_producer_receipt(run, assignment=assignment, selection_result=selected, phase_prefix=prefix)
    roots = {receipt.proposal.root_id: run.directory}
    return run, runner, owner, assignment, selected, effective, receipt, roots


def test_current_selected_context_reaches_both_native_roles_and_cold_owner_rederives_it(tmp_path, monkeypatch):
    run, runner, owner, assignment, selected, _, receipt, roots = native_case(tmp_path, monkeypatch, with_current_context=True)
    try:
        expected = public_selection_context_from_owner(owner, selection=owner.selection)
        for reference in (receipt.proposal, receipt.assessment):
            artifact = json.loads((run.directory / reference.path).read_bytes())
            packet = json.loads(artifact["history"][0]["content"])
            assert packet["current_selection_context"] == expected
            assert packet["current_selection_context"]["selected_characters"] == [
                row.model_dump(mode="json") for row in owner.selection.characters]
            assert packet["envelope"] == assignment.envelope.model_dump(mode="json")
        qualify_public_selection(receipt, owner=owner, basis=owner.basis, selection=owner.selection,
            library=run.library, roots=roots).validate()
        proposal, _ = qualify_public_selection_review(receipt.proposal, receipt.assessment,
            assignment=assignment, library=run.library, roots=roots)
        assert proposal == selected.proposal
        qualify_public_selection_review(receipt.proposal, receipt.assessment,
            assignment=assignment, library=run.library, roots=roots, current_selection_context=expected)
        # Assignment-only reading authenticates native input; it grants no current-owner capability.
        assert not qualify_public_selection_assignment(receipt, assignment=assignment, library=run.library, roots=roots).owner_checked
        altered = {**expected, "selected_landmarks": [{"id": "foreign-choice"}]}
        with pytest.raises(ValueError, match="current context differs"):
            qualify_public_selection_review(receipt.proposal, receipt.assessment,
                assignment=assignment, library=run.library, roots=roots, current_selection_context=altered)
        monkeypatch.setattr("pipeline.research.guide_public_selection_io.public_selection_context_from_owner",
            lambda *args, **kwargs: altered)
        with pytest.raises(ValueError, match="current context differs"):
            qualify_public_selection(receipt, owner=owner, basis=owner.basis, selection=owner.selection,
                library=run.library, roots=roots)
        assert len(runner.dispatches) == 2
    finally:
        run.sources.close()


def test_actual_native_roles_receipts_cold_qualification_and_no_call_replay(tmp_path, monkeypatch):
    run, runner, owner, assignment, selected, effective, receipt, roots = native_case(tmp_path, monkeypatch)
    try:
        assert run.state.data["counters"]["zone-grove-research"] == 1
        assert run.state.data["counters"]["zone-grove-boundary"] == 1
        assert len(runner.dispatches) == 2
        token = qualify_public_selection(receipt, owner=owner, basis=owner.basis,
            selection=owner.selection, library=run.library, roots=roots)
        token.validate()
        assert token.selection == selected and token.effective.packet() == effective.packet()
        source_only = qualify_public_selection_assignment(receipt, assignment=assignment, library=run.library, roots=roots)
        source_only.validate(require_owner=False)
        with pytest.raises(ValueError, match="current-owner authority"):
            source_only.validate()
        replay, _, _ = run_public_selection(run, assignment=assignment)
        assert replay == selected and len(runner.dispatches) == 2
        with pytest.raises(ValueError):
            qualify_public_selection(receipt.model_copy(update={"assessment": receipt.proposal}), owner=owner,
                basis=owner.basis, selection=owner.selection, library=run.library, roots=roots)
        changed = assignment.model_copy(deep=True)
        changed.envelope.source_owner_sha256 = "e" * 64
        with pytest.raises(ValueError, match="current assignment"):
            qualify_public_selection_assignment(receipt, assignment=changed, library=run.library, roots=roots)
    finally:
        run.sources.close()


def test_native_revision_receipt_binds_successful_pair_and_cold_replays_without_calls(tmp_path, monkeypatch):
    run, runner, owner, assignment, selected, effective, receipt, roots = native_case(
        tmp_path, monkeypatch, outcomes=("revise", "pass"))
    try:
        assert len(runner.dispatches) == 4
        assert run.state.data["counters"]["zone-grove-research"] == 2
        assert run.state.data["counters"]["zone-grove-boundary"] == 2
        assert receipt.proposal.path.endswith("guide-public-selection-revision-1.json")
        assert receipt.assessment.path.endswith("guide-public-selection-revision-1-check.json")
        assert receipt.selection.path.endswith("guide-public-selection-revision-1-accepted.json")
        token = qualify_public_selection(receipt, owner=owner, basis=owner.basis,
            selection=owner.selection, library=run.library, roots=roots)
        token.validate()
        assert token.selection == selected and token.effective.packet() == effective.packet()
        from pipeline.research.guide_owner_inputs import owner_producer_binding

        proposal_ref = owner_producer_binding(run, "editorial/zone-grove/guide-public-selection.json")
        assessment_ref = owner_producer_binding(run, "editorial/zone-grove/guide-public-selection-check.json")
        proposal, assessment = qualify_public_selection_review(proposal_ref, assessment_ref,
            assignment=assignment, library=run.library, roots=roots)
        assert assessment.disposition == "revise"
        assert assessment.proposal_sha256 == digest(proposal.model_dump(mode="json"))
        assert len(runner.dispatches) == 4
        with pytest.raises(ValueError):
            qualify_public_selection_review(assessment_ref, proposal_ref,
                assignment=assignment, library=run.library, roots=roots)
    finally:
        run.sources.close()


def test_public_assignment_stays_stable_after_planner_only_original_addition(tmp_path, monkeypatch):
    run, _, owner, assignment, _, _, receipt, roots = native_case(tmp_path, monkeypatch)
    try:
        original = next(iter(owner.source_records.values()))
        record = run.library.read(original["document_id"], selection=original.get("block_id"), start=1, max_chars=10)["units"][0]
        records = {**owner.source_records, record["evidence_id"]: record}
        extended = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=run.library,
            records=records, by_owner={**owner.by_owner, "planning": {record["evidence_id"]}},
            selection=owner.selection, selection_proposal=owner.selection_proposal)
        assert extended.snapshot_sha256 != owner.snapshot_sha256
        current = public_selection_assignment_from_owner(extended, basis=owner.basis,
            selection=owner.selection, library=run.library)
        assert current == assignment
        qualify_public_selection(receipt, owner=extended, basis=owner.basis,
            selection=owner.selection, library=run.library, roots=roots).validate()
    finally:
        run.sources.close()


def normalized_owner_arguments(tmp_path):
    library, old_basis, _, selection, old_owner, _ = qualified_arguments(tmp_path)
    depiction = old_basis.brief.depiction.model_copy(update={"local_situation": old_basis.boundary.entry_situation}, deep=True)
    brief = old_basis.brief.model_copy(update={"depiction": depiction}, deep=True)
    basis = replace(old_basis, brief=brief, research=old_basis.research.model_copy(update={"brief": brief}, deep=True))
    owner = _verified_owner_inputs(basis=basis, entries=old_owner.entries, library=library,
        records=old_owner.source_records, by_owner=old_owner.by_owner,
        selection=selection, selection_proposal=old_owner.selection_proposal)
    authored = authoring_basis_with_entry_dispositions(basis, owner.selection_proposal.questions,
        library=library, offered_evidence_ids=set(owner.authorized_original_ids), entries=owner.entries, selection=selection)
    return library, owner, authored


def test_lawful_final_selection_answer_updates_original_owner_without_erasing_unknown_audit(tmp_path):
    library, owner, basis = normalized_owner_arguments(tmp_path)
    before = owner.entries.source_questions[0].model_dump(mode="json")
    origins, current = owner_question_maps(basis, owner)
    assert origins["entries", "opening-route"].status == "open"
    assert current["entries", "opening-route"].status == "resolved"
    assert ("selection", "opening-route") not in current
    assignment = public_selection_assignment_from_owner(owner, basis=basis, selection=owner.selection, library=library)
    assert not assignment.remaining_dependencies
    assert owner.entries.source_questions[0].model_dump(mode="json") == before


def test_existing_boundary_scope_does_not_resurrect_an_unchanged_material_unknown(tmp_path):
    library, owner, _ = normalized_owner_arguments(tmp_path)
    eid = next(iter(owner.source_records))
    payload = research(eid)
    boundary = scoped_boundary(payload, eid)
    payload.brief.depiction.local_situation = boundary.entry_situation
    payload.brief.constraints = [row.model_copy(deep=True) for row in boundary.constraints]
    # The final unrelated entry answer is still retained separately by its owner.
    basis = replace(owner.basis, brief=payload.brief, research=payload, boundary=boundary)
    owner = _verified_owner_inputs(basis=basis, entries=entries_for(basis), library=library,
        records=owner.source_records, by_owner=owner.by_owner, selection=owner.selection,
        selection_proposal=SelectionProposal(landmarks=[], characters=[], questions=[], coverage=[]))
    authored = authoring_basis_with_entry_dispositions(basis, [], library=library,
        offered_evidence_ids=set(owner.authorized_original_ids), entries=owner.entries, selection=owner.selection)
    assignment = public_selection_assignment_from_owner(owner, basis=authored, selection=owner.selection, library=library)
    assert not assignment.remaining_dependencies and not assignment.remaining_omissions
    assert assignment.original_brief.open_questions[0].material
    assert assignment.original_brief.open_questions[0].status == "open"


def test_existing_qualified_entry_scope_keeps_unknown_private_without_readding_its_duty(qualified):
    values, old_basis, entries, selection, questions = qualified
    depiction = old_basis.brief.depiction.model_copy(update={"local_situation": old_basis.boundary.entry_situation}, deep=True)
    brief = old_basis.brief.model_copy(update={"depiction": depiction}, deep=True)
    basis = replace(old_basis, brief=brief, research=old_basis.research.model_copy(update={"brief": brief}, deep=True))
    proposal = SelectionProposal(landmarks=[], characters=[], questions=questions, coverage=[])
    records = {eid: {key: value for key, value in values["library"].record(eid).items() if key != "pointer"}
        for eid in values["offered_evidence_ids"]}
    owner = _verified_owner_inputs(basis=basis, entries=entries, library=values["library"], records=records,
        by_owner={"basis": set(records), "entries": set(records), "selection": set(records)},
        selection=selection, selection_proposal=proposal)
    authored = authoring_basis_with_entry_dispositions(basis, questions, library=values["library"],
        offered_evidence_ids=set(records), entries=entries, selection=selection)
    assignment = public_selection_assignment_from_owner(owner, basis=authored, selection=selection, library=values["library"])
    assert {row.question.key for row in assignment.remaining_dependencies} == {"map-unknown"}
    assert assignment.original_brief.open_questions[0].status == "open"
    assert assignment.original_brief.open_questions[0].material
    assert {row.subject for row in assignment.remaining_omissions} == {"Mixed map precision", "Unlinked cause"}
