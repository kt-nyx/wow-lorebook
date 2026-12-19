"""Owner/version handoffs reach the real consumer without dispatch or fetching."""
import json
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction  # noqa: F401
from test_guide_correction_entries import basic
from test_guide_entries import selection_unit_owner_inputs
from test_guide_research import entry_question

from pipeline.research import guide_correction_entries as entry_module
from pipeline.research import guide_corrections as correction_module
from pipeline.research import guide_entries as selection_module
from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    GuideCorrectionRequestV2,
    parse_correction_request_json,
    validate_correction_request,
)
from pipeline.research.guide_decision_context import (
    build_decision_context,
    resolve_decision_context,
)
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_entries import SelectionProposal
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.models import Question
from pipeline.research.results import read_research_result
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import ResearchConfiguration, _Run


def context_fixture(tmp_path, correction):  # noqa: F811
    request, snapshot, roots = correction
    library, _, basis, before = basic(tmp_path)
    ids = sorted(before.offered_evidence_ids)
    assert len(ids) > 1
    old = Question.model_validate({**entry_question(ids[0]), "resolution_or_null": "Entry research assessment."})
    later = old.model_copy(update={"evidence_ids": ids[:2], "resolution_or_null": "Later selection assessment."})
    entries = replace(before, source_questions=(old,), story_decisions=before.story_decisions.model_copy(
        update={"source_gaps": [old]}))
    inputs = SimpleNamespace(entries=entries, basis=basis, selection_proposal=SimpleNamespace(questions=[later]),
        library=library, artifact_roles=request.inputs, page_id=request.page_id, depiction_key=request.depiction_key,
        parent_manifest=request.parent_manifest, source_bindings=request.sources)
    prepared = build_decision_context(inputs, "entries")
    data = {**request.model_dump(mode="json"), "schema_version": "guide_correction_request.v2",
        "question_revisions": {q.key: q.question_sha256 for q in prepared.context.owner_question_versions},
        "decision_context": prepared.context.model_dump(mode="json")}
    v2 = GuideCorrectionRequestV2.model_validate_json(json.dumps(data))
    return inputs, v2, replace(snapshot, question_revisions=v2.question_revisions, decision_context=prepared.context), roots


def test_context_selects_actual_owner_version_and_retains_later_assessment(tmp_path, correction):  # noqa: F811
    inputs, request, snapshot, roots = context_fixture(tmp_path, correction)
    decision = resolve_decision_context(inputs, request.decision_context)
    prepared = entry_module.prepare_entry_correction(inputs, request, source_followup=True)
    assert prepared.source_questions == inputs.entries.source_questions
    assert prepared.original_questions[0].resolution_or_null == "Entry research assessment."
    assert decision.selection_questions[0].resolution_or_null == "Later selection assessment."
    assert request.decision_context.owner_question_versions[0].assessment_role == "entry_source_questions"
    admission = validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000)
    assert admission.request_sha256 == digest(request.model_dump(mode="json"))
    assert isinstance(parse_correction_request_json(request.model_dump_json()), GuideCorrectionRequestV2)


def test_v1_roundtrip_and_import_digest_formula_remain_exact(correction):  # noqa: F811
    request, snapshot, roots = correction
    before = request.model_dump(mode="json")
    restored = parse_correction_request_json(request.model_dump_json())
    assert restored.model_dump(mode="json") == before
    assert "decision_context" not in restored.model_dump(mode="json")
    admitted = validate_correction_request(restored, roots=roots, snapshot=snapshot, now_unix=1000)
    assert admitted.import_specification_sha256 == digest({
        "inputs": [r.model_dump(mode="json") for r in request.inputs],
        "sources": request.sources.model_dump(mode="json"),
        "parent": request.parent_manifest.model_dump(mode="json"),
        "root": request.root_manifest.model_dump(mode="json"),
        "parent_records": [r.model_dump(mode="json") for r in admitted.parent_records]})


@pytest.mark.parametrize("change", ["selection_role", "owner_records", "sources", "missing_key", "duplicate", "identity"])
def test_context_negatives_reject_before_any_owner_action(tmp_path, correction, change):  # noqa: F811
    inputs, request, _, _ = context_fixture(tmp_path, correction)
    if change == "selection_role":
        selected = request.decision_context.assessment_sets[-1].questions
        context = request.decision_context.model_copy(update={"owner_question_versions": selected})
        request = request.model_copy(update={"decision_context": context,
            "question_revisions": {q.key: q.question_sha256 for q in selected}})
    elif change == "owner_records":
        entries = inputs.entries
        changed = entries.story_decisions.model_copy(deep=True)
        changed.groups[0].entries[0].kind = "principal"
        inputs.entries = replace(entries, story_decisions=changed)
    elif change == "sources":
        inputs.source_bindings = inputs.source_bindings.model_copy(update={"delivery_scope_sha256": digest("changed")})
    elif change == "missing_key":
        # V1 must also bind the full owner set; empty subsets are not readiness.
        data = request.model_dump(mode="json")
        data.pop("decision_context")
        data.update(schema_version="guide_correction_request.v1", question_revisions={})
        request = parse_correction_request_json(json.dumps(data))
    elif change == "duplicate":
        inputs.entries = replace(inputs.entries, source_questions=inputs.entries.source_questions * 2)
    else:
        old = inputs.entries.source_questions[0]
        inputs.entries = replace(inputs.entries, source_questions=(old.model_copy(update={"question": "Changed identity?"}),))
    with pytest.raises(ValueError):
        entry_module.prepare_entry_correction(inputs, request, source_followup=True)


def test_real_entry_consumer_uses_prepared_source_baseline_without_dispatch(tmp_path, correction, monkeypatch):  # noqa: F811
    inputs, request, _, _ = context_fixture(tmp_path, correction)

    class PhaseReached(Exception):
        pass

    def first_phase(run, **kwargs):
        packet = kwargs["packet"]
        assert packet["prior_source_questions"] == [q.model_dump(mode="json") for q in inputs.entries.source_questions]
        assert "retained_selection_questions" not in packet
        raise PhaseReached

    monkeypatch.setattr(entry_module, "_phase", first_phase)
    # No source session, save, client or ledger exists; touching one fails.
    run = SimpleNamespace(library=inputs.library, config=ResearchConfiguration())
    # No provider index means no optional retained-provider leads in this fixture.
    inputs.provider_index = None
    with pytest.raises(PhaseReached):
        entry_module.run_entry_correction(run, inputs, request, map_catalog=None, source_followup=True)


@pytest.mark.parametrize("drop_evidence", [False, True])
def test_selection_continuation_delivers_later_evidence_and_validates_both_assessments(
    tmp_path, correction, monkeypatch, drop_evidence,  # noqa: F811
):
    selection_unit_owner_inputs(monkeypatch)
    inputs, request, _, _ = context_fixture(tmp_path, correction)
    old, later = inputs.entries.source_questions[0], inputs.selection_proposal.questions[0]
    # Deliberately omit the later evidence from the incoming compressed packet.
    packet = select_guide_sources(inputs.library, offered_evidence_ids={old.evidence_ids[0]},
        required_evidence_ids=old.evidence_ids)
    entries = replace(inputs.entries, source_packet=packet)
    proposal = SelectionProposal(landmarks=[], characters=[], coverage=[], questions=[old if drop_evidence else later])
    seen = []

    def finalize(value, **kwargs):
        seen.append(value)
        return SimpleNamespace()

    monkeypatch.setattr(selection_module, "finalize_selection", finalize)

    class Completed(Exception):
        pass

    def phase(*args, **kwargs):
        body = args[5]
        offered = set(packet_original_records(body))
        assert set(later.evidence_ids) <= offered
        assert body["prior_source_questions"] == [old.model_dump(mode="json")]
        assert body["retained_selection_questions"] == [later.model_dump(mode="json")]
        assert body["decision_context_sha256"] == digest(request.decision_context.model_dump(mode="json"))
        kwargs["semantic_validator"](proposal, offered)
        raise Completed

    run = SimpleNamespace(library=inputs.library, directory=tmp_path / "child", config=ResearchConfiguration(),
        remaining_before_phase=lambda *_: 40, save=lambda *_: None, phase=phase)
    expected = ValueError if drop_evidence else Completed
    with pytest.raises(expected):
        selection_module.selection_phase(run, inputs.basis, entries, retained_selection_questions=(later,),
            decision_context_sha256=digest(request.decision_context.model_dump(mode="json")))
    assert bool(seen) is (not drop_evidence)


def test_unknown_request_version_is_explicit(correction):  # noqa: F811
    request, _, _ = correction
    data = request.model_copy(update={"schema_version": "guide_correction_request.v99"})
    with pytest.raises(CorrectionContractProblem, match="schema_unsupported"):
        parse_correction_request_json(data.model_dump_json())


def test_v2_actual_child_report_round_trips_cold_with_exact_context(tmp_path, correction, monkeypatch):  # noqa: F811
    inputs, request, snapshot, roots = context_fixture(tmp_path, correction)
    request = request.model_copy(update={"execution": request.execution.model_copy(update={"configuration": {
        **request.execution.configuration, "publication_format": "guide-v2"}})})
    admitted = validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000)
    inputs.artifact_roots, inputs.import_sha256 = roots, digest("verified imported inputs")
    lineage = dict(schema_version="guide_correction_lineage.v1", root_run_id=request.correction_root_run_id,
        root_manifest_raw_sha256=request.root_manifest.raw_sha256, parent_run_id=request.parent_run_id,
        parent_manifest_raw_sha256=request.parent_manifest.raw_sha256, page_id=request.page_id,
        request_sha256=admitted.request_sha256, import_specification_sha256=admitted.import_specification_sha256,
        claim_sha256=digest("fake local claim"), absolute_deadline_unix=request.execution.absolute_deadline_unix)
    frozen = dict(run_id=request.execution.child_run_id, campaign_id=request.execution.campaign_id,
        configuration=request.execution.configuration, guide_correction_lineage=lineage)
    run = SimpleNamespace(directory=admitted.canonical_output_path, run_id=request.execution.child_run_id,
        manifest=dict(schema_version="research_run.v1", frozen=frozen, frozen_digest=digest(frozen), artifacts={}),
        config=ResearchConfiguration.from_record(request.execution.configuration),
        state=SimpleNamespace(transition=lambda *_: None), library=inputs.library)
    run.save = lambda path, value: _Run.save(run, path, value)

    def stop(*args, **kwargs):
        raise CorrectionContractProblem("offline owning stage deliberately stopped")

    monkeypatch.setattr(correction_module, "run_entry_correction", stop)
    report = correction_module._execute_child(run, inputs, request, admitted)
    cold = read_research_result(run.directory)
    assert cold.report == report and not cold.complete
    assert json.loads((run.directory / "correction/decision-context.json").read_bytes()) == request.decision_context.model_dump(mode="json")
    changed = request.decision_context.model_dump(mode="json")
    changed["sources"]["registry_sha256"] = digest("different context")
    raw = canonical_bytes(changed)
    (run.directory / "correction/decision-context.json").write_bytes(raw)
    run.manifest["artifacts"]["correction/decision-context.json"] = sha256(raw).hexdigest()
    (run.directory / "run-manifest.json").write_bytes(canonical_bytes(run.manifest))
    with pytest.raises(ValueError, match="context"):
        read_research_result(run.directory)
