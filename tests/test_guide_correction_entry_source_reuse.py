"""Reuse authenticated source data without copying a native phase or old state."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_entries import FakeRun, basic, owner_request
from test_guide_implementation_retest import fixture as historical_fixture
from test_guide_maps import observation, qualified_catalog

from pipeline.research import guide_correction_inputs
from pipeline.research.guide_correction_contracts import verify_artifact_binding
from pipeline.research.guide_correction_cycle import (
    DevelopmentCycleAuthority,
    QualifiedDevelopmentCycle,
)
from pipeline.research.guide_correction_entries import run_entry_correction
from pipeline.research.guide_entries import EntryMapPayload, EntryMapProposal, EntrySourcePayload
from pipeline.research.guide_stories import story_family_id
from pipeline.research.models import Question
from pipeline.research.runtime import canonical_bytes, digest


def reuse_case(tmp_path, correction):
    library, quests, basis, parent = basic(tmp_path)
    eid = quests[0].field_evidence["description"][0]
    old = Question(key="retained-landmark", question="Which memorial has already been qualified?",
        affected_keys=["uther-s-tomb", basis.metadata.id], material=True, status="resolved", evidence_ids=[eid],
        resolution_or_null="Retain the earlier memorial judgment.", next_discriminating_source_or_null=None)
    prior = parent.story_decisions.model_copy(deep=True)
    prior.source_gaps = [old]
    parent = replace(parent, story_decisions=prior, source_questions=(old,))
    route = story_family_id(basis.metadata.id, quests[0]) + "-shared-main"
    added = Question(key="retained-new-entry-precision", question="Does a separate initial-offer condition remain unknown?",
        affected_keys=[route], material=True, status="open", evidence_ids=[eid], resolution_or_null=None,
        next_discriminating_source_or_null="An original condition record.")
    payload = EntrySourcePayload(coverage_evidence_ids=[eid], questions=[old, added], research_notes=[])
    retained = SimpleNamespace(payload=payload, offered_evidence_ids=parent.offered_evidence_ids,
        proof_receipt={"schema_version": "fixture_qualified_source_reuse.v1", "issued_originals": 0,
                       "retained_source_errors": ["unoffered-handle"], "payload_sha256": digest(payload.model_dump(mode="json"))})
    proposal = prior.model_copy(deep=True)
    proposal.source_gaps = [old, added]
    proposal.groups[0].entries[0].kind = "principal"
    maps = EntryMapPayload(entries=[EntryMapProposal(route_key=route, coordinates=observation(quests[0]),
        external_coordinate_id=None)], questions=[old, added])
    request = owner_request(correction, parent, page=basis.metadata.id,
        affected=(basis.metadata.id, "records", "shared-main", route),
        allowed=(("records", "entries"), (route, "map_resolutions"),
                 (basis.metadata.id, "questions"), (basis.metadata.id, "gaps")))
    inputs = SimpleNamespace(basis=basis, entries=parent, library=library, map_proposals={})
    run = FakeRun(tmp_path, library, {"correction-entry-decision": proposal, "correction-entry-maps": maps})
    run.sources.view = SimpleNamespace(digest=library.source_view_ref)
    return SimpleNamespace(run=run, inputs=inputs, request=request, retained=retained, old=old, added=added)


def test_source_reuse_keeps_parent_admission_basis_and_new_question_without_a_source_call(tmp_path, correction, monkeypatch):
    f = reuse_case(tmp_path, correction)
    checks = []
    def restore(session, result, *, inputs):
        assert session is f.run.sources and result is f.retained and inputs is f.inputs
        assert len(inputs.entries.source_questions) == 1
        checks.append("qualified restore after original snapshot")
    monkeypatch.setattr(guide_correction_inputs, "restore_retained_entry_source", restore, raising=False)
    initial_view = f.run.sources.view
    phase = f.run.phase
    def phase_with_map_view(*args, **kwargs):
        result = phase(*args, **kwargs)
        if args[1].endswith("-maps"):
            f.run.sources.view = SimpleNamespace(digest="qualified-provider-capture-delta")
        return result
    f.run.phase = phase_with_map_view
    map_receipt = {"schema_version": "fixture_retest_map_audit.v1", "accepted": True}
    def audit(session, *, phase_path, before_view, pending, quests, retained_source):
        assert session is f.run.sources and before_view is initial_view and before_view is not session.view
        assert retained_source is f.retained
        assert phase_path.endswith("/correction-entry-maps.json") and len(pending) == 1
        assert {entry.quest_key for _, entry in pending.values()} <= {quest.key for quest in quests}
        assert f.run.calls[-1][0] == "correction-entry-maps"
        assert not any(path.endswith("-owner-check.json") for path in f.run.saved)
        checks.append("qualified map source delta before owner acceptance")
        return map_receipt
    monkeypatch.setattr(guide_correction_inputs, "audit_retest_map_sources", audit)
    original = deepcopy(f.inputs.entries.source_questions)
    result = run_entry_correction(f.run, f.inputs, f.request, map_catalog=qualified_catalog(), retained_source=f.retained)
    assert checks == ["qualified restore after original snapshot", "qualified map source delta before owner acceptance"]
    assert [name for name, _, _ in f.run.calls] == ["correction-entry-decision", "correction-entry-maps"]
    assert f.inputs.entries.source_questions == original
    assert result.before_records[f.request.page_id, "questions"] == digest([q.model_dump(mode="json") for q in original])
    assert result.before_records[f.request.page_id, "questions"] != result.after_records[f.request.page_id, "questions"]
    assert result.entries.source_questions == (f.old, f.added)
    assert result.entries.source_questions[1].status == "open" and result.entries.source_questions[1].material
    assert f.added.question in result.entries.gaps
    audit_path = "correction/retained-entry-source-reuse.json"
    assert f.run.saved[audit_path] == f.retained.proof_receipt and audit_path in result.entries.phase_paths
    assert "editorial/" + f.request.page_id + "/correction-entry-sources.json" not in f.run.saved
    map_audit = "correction/retest-map-source-audit.json"
    assert f.run.saved[map_audit] == map_receipt and map_audit in result.entries.phase_paths


def test_retest_map_source_audit_failure_stops_before_cards_or_owner_acceptance(tmp_path, correction, monkeypatch):
    f = reuse_case(tmp_path, correction)
    monkeypatch.setattr(guide_correction_inputs, "restore_retained_entry_source", lambda *a, **k: None)
    def reject(*args, **kwargs):
        raise ValueError("Unlisted map source growth")
    monkeypatch.setattr(guide_correction_inputs, "audit_retest_map_sources", reject)
    with pytest.raises(ValueError, match="Unlisted map source growth"):
        run_entry_correction(f.run, f.inputs, f.request, map_catalog=qualified_catalog(), retained_source=f.retained)
    assert f.run.calls[-1][0] == "correction-entry-maps"
    assert not any(path.endswith("-owner-check.json") for path in f.run.saved)
    assert "correction/retest-map-source-audit.json" not in f.run.saved


@pytest.mark.parametrize("resolved", [False, True])
def test_completeness_uses_current_map_assessment_without_rewriting_old_story_question(tmp_path, correction, monkeypatch, resolved):
    f = reuse_case(tmp_path, correction)
    old_story = deepcopy(f.run.outputs["correction-entry-decision"].source_gaps)
    current = f.added.model_copy(update={"status": "resolved", "resolution_or_null": "Exact current map proof settles this issue."}) if resolved else f.added
    f.run.outputs["correction-entry-maps"] = f.run.outputs["correction-entry-maps"].model_copy(update={"questions": [f.old, current]})
    monkeypatch.setattr(guide_correction_inputs, "restore_retained_entry_source", lambda *args, **kwargs: None)
    monkeypatch.setattr(guide_correction_inputs, "audit_retest_map_sources", lambda *args, **kwargs: {"fixture": "qualified map chain"})
    result = run_entry_correction(f.run, f.inputs, f.request, map_catalog=qualified_catalog(), retained_source=f.retained)
    assert result.entries.story_decisions.source_gaps == old_story
    assert result.entries.story_decisions.source_gaps[-1].status == "open"
    assert result.entries.source_questions[-1].status == ("resolved" if resolved else "open")
    assert (f.added.question in result.entries.gaps) is (not resolved)


@pytest.mark.parametrize("fault", ["repeat", "old_question", "reader", "inventory", "undelivered", "unqualified"])
def test_reused_source_cannot_skip_existing_proof_question_or_inventory_guards(tmp_path, correction, monkeypatch, fault):
    f = reuse_case(tmp_path, correction)
    def restore(session, result, *, inputs):
        if fault == "reader":
            f.run.library.view_digest = "0" * 64
        if fault == "unqualified":
            raise ValueError("Unqualified retained source receipt")
    monkeypatch.setattr(guide_correction_inputs, "restore_retained_entry_source", restore, raising=False)
    if fault == "old_question":
        f.retained.payload.questions[0] = f.old.model_copy(update={"next_discriminating_source_or_null": "Changed old producer."})
    elif fault == "inventory":
        f.retained.payload.roster_document_ids = ["another-inventory"]
    elif fault == "undelivered":
        f.retained.payload.coverage_evidence_ids = ["not-delivered"]
    with pytest.raises(ValueError):
        run_entry_correction(f.run, f.inputs, f.request, map_catalog=qualified_catalog(), retained_source=f.retained,
                             source_followup=fault == "repeat")
    assert f.run.calls == []
    assert "correction/retained-entry-source-reuse.json" not in f.run.saved


def test_cycle_checkpoint_preserves_historical_root_namespace(tmp_path, correction, monkeypatch):
    """Isolate wrapper composition; the shared proof verifier is tested separately."""
    f = historical_fixture(tmp_path, correction)
    historical = f.authority
    old_roots = {**f.roots, "authorization": tmp_path / "old-authorization", "correction-seed": tmp_path / "old-seed"}
    checkpoint = {"artifact_roots": {key: str(path.resolve()) for key, path in old_roots.items()}, "artifacts": []}
    checkpoint_ref = f.save("original-child", "correction/retained-entry-source-reuse.json", checkpoint)
    f.save("original-child", "correction/implementation-retest-authority.json", historical.model_dump(mode="json"))
    metadata = {"schema_version": "qualified_implementation_retest.v1", "authority_sha256": digest(historical.model_dump(mode="json"))}
    frozen = {"guide_implementation_retest": metadata}
    f.save("original-child", "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {}})
    payload = EntrySourcePayload(coverage_evidence_ids=[], questions=[], research_notes=[])
    verified = guide_correction_inputs.RetainedEntrySourceResult(payload, frozenset(), (), checkpoint_ref,
        "source-phase", old_roots, digest("import"), digest("reader"), digest("capture"),
        checkpoint, digest(checkpoint), guide_correction_inputs._RETAINED_SOURCE_SEAL)
    authority = DevelopmentCycleAuthority(predecessor="original", policy=historical.policy,
        authorization=historical.policy, review=historical.diagnosis, original_claim=historical.original_claim,
        original_request=historical.original_request, predecessor_claim=historical.original_claim,
        predecessor_request=historical.original_request, terminal_manifest=historical.terminal_manifest,
        terminal_runtime=historical.terminal_runtime, terminal_report=historical.terminal_report,
        terminal_successor=historical.terminal_successor, accounting_sha256=digest("accounting"),
        new_request_sha256=digest("new request"), retained_source_checkpoint=checkpoint_ref)
    current_roots = {**f.roots, "authorization": tmp_path / "new-authorization", "correction-seed": tmp_path / "new-seed"}
    cycle = QualifiedDevelopmentCycle(authority, current_roots, {"authority_sha256": digest(authority.model_dump(mode="json"))})
    calls = []

    def static_verifier(inputs, original_root, **kwargs):
        assert kwargs["authority"] == historical and kwargs["artifact_roots"] == old_roots
        calls.append(original_root)
        return verified

    monkeypatch.setattr(guide_correction_inputs, "_verify_retained_entry_source", static_verifier)
    monkeypatch.setattr("pipeline.research.results.read_research_result", lambda *_: None)
    monkeypatch.setattr("pipeline.research.guide_correction_runtime.qualify_implementation_retest",
        lambda *_a, **_k: pytest.fail("historical retest must not be requalified"))
    result = guide_correction_inputs.load_cycle_entry_source(SimpleNamespace(), cycle)
    assert calls == [f.roots["original-child"].resolve()]
    assert result.artifact_roots["authorization"] == old_roots["authorization"]
    assert result.artifact_roots["correction-seed"] == old_roots["correction-seed"]
    rebased = result.proof_receipt["artifacts"][-1]
    assert rebased["root_id"] == "cycle-checkpoint-artifact"
    binding = checkpoint_ref.model_copy(update={"root_id": rebased["root_id"]})
    assert verify_artifact_binding(binding, result.artifact_roots).value == checkpoint
    assert canonical_bytes(verified.proof_receipt) == canonical_bytes(checkpoint)
