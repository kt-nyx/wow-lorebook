"""Optional presence stays unknown while two native source owners scope its effect."""
import json
import time
from copy import deepcopy
from hashlib import sha256

import guide_catalog_fixture
import pytest
from guide_catalog_fixture import complete_pair
from test_guide_accepted_prefix_v3 import PrefixQualityRunner
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.ai.config import AISettings
from pipeline.research.guide_correction_contracts import GuideCorrectionRequestV5
from pipeline.research.guide_correction_inputs import load_parent_inputs
from pipeline.research.guide_corrections import execute_guide_correction, execution_profile
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_question_dependencies import (
    RosterQuestionRelevanceScope,
    roster_question_relevance_context,
)
from pipeline.research.runtime import canonical_bytes, digest


class RelevanceRunner(StoryPrefixQualityRunner):
    parent = True

    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        packet = json.loads(prompt["conversation"][0]["content"])
        page = packet.get("subject", {}).get("id")
        if terminal == "submit_question_assessment":
            context = packet["roster_question_relevance_context"]
            question = packet["original_question"]
            return {"name": terminal, "arguments": dict(schema_version="owner_question_assessment.v1",
                question_ref=dict(owner="entries", key=question["key"], question_sha256=digest(question)),
                owner_id="source-owner", predecessor_assessment_sha256=None, disposition="precision_not_required",
                assessed_question=question, dependent_keys=[context["scope"]["row_key"]],
                evidence_ids=list(packet_original_records(packet)),
                retained_safe_meaning_keys=context["retained_safe_meaning_keys"],
                reason="The actual guardian remains represented. The outside clerk has no demonstrated local story or encounter role; presence remains unknown.")}
        if terminal == "submit_independent_question_assessment":
            return {"name": terminal, "arguments": dict(schema_version="independent_question_assessment.v1",
                owner_assessment_sha256=packet["owner_assessment_sha256"], assessor_id="independent-source",
                assessor_role="source", verdict="accept", evidence_ids=list(packet_original_records(packet)),
                retained_safe_meaning_keys=packet["roster_question_relevance_context"]["retained_safe_meaning_keys"],
                reason="Independent originals preserve the guardian and the uncertain outside clerk without an absence assertion.")}
        if terminal == "submit_entry_sources" and "entry_source_coverage_reconciliation" in packet:
            rows = deepcopy(packet["required_coverage"])
            for row in rows:
                if self.parent:
                    continue
                row.update(status="source_backed", reason="All required current guardians are represented; optional unknown clerk precision is independently scoped.")
            return {"name": terminal, "arguments": dict(candidates=[], roster_document_ids=[], coverage=rows,
                coverage_evidence_ids=list(packet_original_records(packet)), questions=packet["prior_source_questions"], research_notes=[])}
        if terminal == "submit_caption_observations" and not any(
                "ancient trees" in row["text"] for row in packet_original_records(packet).values()):
            return PrefixQualityRunner.response(self, prompt)
        result = super().response(prompt)
        if page == "instance-school" and terminal in {"submit_guide_research", "submit_reconciled_research"}:
            eid = next(iter(packet_original_records(packet)))
            result["arguments"]["coverage"] = [dict(key="school-characters", section="characters", required=True,
                candidate_keys=[], evidence_ids=[eid], status="gap", reason="Current guardian coverage awaits independent classification.")]
        if page == "instance-school" and terminal == "submit_roster_floor":
            records = packet_original_records(packet)
            eid = next(eid for eid,row in records.items() if "Courier Quill" in row["text"])
            proposal = result["arguments"]["proposal"]
            proposal["rows"].append(dict(observed_name="Courier Quill", classification="unresolved", evidence_ids=[eid],
                classification_evidence_ids=[eid], reason="The clerk's local presence is unknown; no boss or local story role is established."))
            proposal["new_questions"].append(dict(key="clerk-local-presence", question="Does the outside clerk appear locally?",
                affected_keys=["instance-school"], material=True, evidence_ids=[eid], status="open",
                next_discriminating_source_or_null="Check a current local presence original.", resolution_or_null=None))
        if page == "instance-school" and terminal == "submit_cast_research":
            extra = packet["independent_roster_rows"][1]
            result["arguments"]["rows"].append({**extra, "actor_keys": []})
            result["arguments"]["source_gaps"] = ["clerk-local-presence: The clerk's local presence remains unknown."]
        if terminal == "submit_guide_selection" and page == "instance-school":
            result["arguments"]["questions"] = packet["prior_source_questions"]
        if self.parent and terminal == "submit_public_selection" and packet.get("envelope", {}).get("page_id") == "instance-school":
            result["arguments"]["decisions"][0]["evidence_ids"] = ["unread-proof"]
        if terminal == "submit_roster_floor":
            from pipeline.research.guide_roster_proposals import InitialRosterFloorSubmission
            result["arguments"] = InitialRosterFloorSubmission.model_validate(result["arguments"]).model_dump(mode="json")
        return result


@pytest.fixture(scope="module")
def relevance_parent(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("roster-relevance-parent")
    monkeypatch = pytest.MonkeyPatch()
    runner = RelevanceRunner()
    original_normalize = guide_catalog_fixture.normalize_wikitext
    def normalize(raw, **kwargs):
        if kwargs["identity"].canonical_title == "The School":
            raw += "\nCourier Quill is a market clerk outside the School. A test-build scene mentions the clerk, but current local presence is unknown."
        return original_normalize(raw, **kwargs)
    monkeypatch.setattr(guide_catalog_fixture, "normalize_wikitext", normalize)
    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", lambda: runner)
    original = guide_catalog_fixture.run_guide_preview
    monkeypatch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *args,**kwargs:
        original(*args, **{**kwargs, "quality_contract": "guide_quality.v1"}))
    parent = complete_pair(tmp_path / "parent", monkeypatch)
    parent.ledger.close_run(parent.directory.name, "incomplete")
    assert (parent.directory / "editorial/instance-school/guide-selection.json").is_file(), parent.report
    assert not (parent.directory / "editorial/instance-school/guide-plan-0.json").exists(), parent.report
    yield parent
    monkeypatch.undo()


@pytest.fixture(scope="module")
def relevance_loaded(relevance_parent, tmp_path_factory):
    return load_parent_inputs(relevance_parent.directory,"instance-school",seed_root=tmp_path_factory.mktemp("relevance-loaded") / "seed")


@pytest.mark.parametrize("technical_retry", [False, True, "accepted_continuation"])
def test_native_relevance_correction_fresh_selection_composition_and_cold_import(relevance_parent, relevance_loaded, tmp_path, monkeypatch, correction, technical_retry):
    parent = relevance_parent
    loaded = relevance_loaded
    cast = loaded.entries.cast
    row = next(row for row in cast.rows if row.proposal.observed_name == "Courier Quill")
    question = next(q for q in loaded.entries.source_questions if q.key == "clerk-local-presence")
    scope = RosterQuestionRelevanceScope(row_key=row.proposal.key, row_sha256=digest(row.model_dump(mode="json")),
        question_key=question.key, question_sha256=digest(question.model_dump(mode="json")),
        source_gap=cast.gaps[0], source_gap_sha256=digest(cast.gaps[0]))
    runner = RelevanceRunner()
    runner.parent = False
    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.research_tokens import CodexTokenEstimate

    executable = parent.directory.parent / "codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model))
    ledger = json.loads(parent.ledger.path.read_bytes())
    original_ledger_bytes=parent.ledger.path.read_bytes()
    case_label="continuation" if technical_retry=="accepted_continuation" else "technical" if technical_retry else "ordinary"
    child_id="research-codex-roster-relevance-"+case_label
    assert child_id not in ledger["runs"]
    original_operations = deepcopy(ledger["operations"])
    parent_manifest_before = (parent.directory / "run-manifest.json").read_bytes()
    snapshot = loaded.correction_snapshot("entries", campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"])
    raw = correction[0].model_dump(mode="json")
    mutations = {(loaded.page_id,field) for field in ("cast_obligations","roster_relevance","coverage","gaps")}
    artifacts = next(role.artifacts for role in loaded.artifact_roles if role.role == "original_evidence")
    raw["justification"].update(target_keys=[loaded.page_id,scope.row_key], original_evidence_ids=list(question.evidence_ids),
        original_artifacts=[ref.model_dump(mode="json") for ref in artifacts])
    raw["adjudication"].update(target_keys=[loaded.page_id,scope.row_key], justification_sha256=digest(raw["justification"]),
        parent_manifest_raw_sha256=loaded.parent_manifest.raw_sha256, page_id=loaded.page_id,page_sha256=None,
        source_bindings_sha256=digest(loaded.source_bindings.model_dump(mode="json")),original_evidence_ids=list(question.evidence_ids))
    auth=tmp_path/"authorization"
    def record(name,value):return save_binding(auth,name,value).model_copy(update={"root_id":"authorization"}).model_dump(mode="json")
    config=json.loads((parent.directory/"run-manifest.json").read_bytes())["frozen"]["configuration"]
    from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation
    allocation=entry_prefix_allocation(loaded,parent.ledger.path,child_run_id=child_id)
    config.update(allocation["remaining"])
    raw.update(schema_version="guide_correction_request.v5",kind="roster_question_relevance", parent_run_id=loaded.parent_run_id,
        parent_manifest=loaded.parent_manifest.model_dump(mode="json"),correction_root_run_id=loaded.parent_run_id,
        root_manifest=loaded.parent_manifest.model_dump(mode="json"),page_id=loaded.page_id,depiction_key=loaded.depiction_key,
        parent_page_sha256=None,affected_keys=[loaded.page_id,scope.row_key],
        allowed_mutations=[dict(target_key=k,field_name=f) for k,f in mutations],
        preserved_records=[dict(target_key=k,field_name=f,canonical_sha256=value) for (k,f),value in snapshot.record_hashes.items() if (k,f) not in mutations],
        question_revisions=dict(snapshot.question_revisions),inputs=[role.model_dump(mode="json") for role in loaded.artifact_roles],
        sources=loaded.source_bindings.model_dump(mode="json"),decision_context=snapshot.decision_context.model_dump(mode="json"),
        roster_relevance=scope.model_dump(mode="json"),justification_artifact=record("justification.json",raw["justification"]),
        adjudication_artifact=record("adjudication.json",raw["adjudication"]))
    raw["execution"].update(child_run_id=child_id,output_path=str(tmp_path/child_id),
        campaign_id=ledger["campaign_id"],campaign_max_calls=ledger["max_calls"],campaign_max_tokens=ledger["max_tokens"],
        configuration=config,profile=execution_profile(client).model_dump(mode="json"),absolute_deadline_unix=time.time()+600)
    request=GuideCorrectionRequestV5.model_validate_json(canonical_bytes(raw))
    path=auth/"request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    campaigns=tmp_path/"campaigns"
    campaigns.mkdir()
    campaign=campaigns/(ledger["campaign_id"]+".json")
    campaign.write_bytes(original_ledger_bytes)
    retry_options = {"lineage_roots": {"authorization": auth}}
    parent_root=parent.directory
    if technical_retry == "accepted_continuation":
        from accepted_entry_continuation_fixture import prepare_accepted_entry_continuation
        request,path,parent_root,retry_options,preserved_failure=prepare_accepted_entry_continuation(
            request,path,loaded,settings,campaigns,monkeypatch,runner)
    elif technical_retry:
        from technical_retest_fixture import prepare_native_technical_retry
        request, path, retry_options, preserved_failure = prepare_native_technical_retry(
            request, path, loaded, settings, campaigns, monkeypatch, runner, zero=False)
    result=execute_guide_correction(path,parent_root,tmp_path/"execution-seed",settings=AISettings(codex_executable=executable),
        campaign_root=campaigns,**retry_options)
    assert result.complete,result
    output=tmp_path/request.execution.child_run_id
    cold=load_parent_inputs(output,loaded.page_id,seed_root=tmp_path/"cold")
    assert cold.entries.source_questions==loaded.entries.source_questions
    assert cold.entries.cast.rows==cast.rows
    assert cold.entries.cast.actors==cast.actors
    assert cold.entries.cast.required_roster_keys==cast.required_roster_keys
    assert cold.entries.cast.pending_rank_coverage==cast.pending_rank_coverage
    assert not cold.entries.cast.gaps and not cold.entries.gaps
    assert cold.selection.inventory_complete
    assert not cold.selection.inventory_gaps
    assert cold.entries.source_packet["roster_question_relevance"]["scope"]==scope.model_dump(mode="json")
    assert cold.prepared_draft is not None
    source_root = cold.entries.source_packet["roster_question_relevance"]["owner_assessment"]["root_id"]
    coverage = json.loads((cold.owner_inputs.artifact_roots[source_root] /
        ("editorial/" + loaded.page_id + "/correction-entry-coverage.json")).read_bytes())
    coverage_packet = json.loads(coverage["history"][0]["content"])
    assert coverage_packet["qualified_decision_views"]["decisions"][0]["path"] == ["frozen_cast"]
    assert "source_evidence_ids" in coverage_packet["frozen_cast"]["actors"][0]
    assessment = coverage_packet["qualified_question_assessments"][0]
    assert assessment["owner_assessment"]["disposition"] == "precision_not_required"
    assert assessment["owner_assessment"]["assessed_question"]["status"] == "open"
    assert assessment["independent_assessment"]["verdict"] == "accept"
    assert assessment["owner_assessment_sha256"] == digest(assessment["owner_assessment"])
    if technical_retry is False:
        from pipeline.research.guide_correction_inputs import _completed_phase, _Root
        from pipeline.research.guide_owner_inputs import _verify_entry_source_coverage
        from pipeline.research.guide_question_dependencies import (
            accepted_roster_question_assessments,
        )

        native = []
        for ref in cold.owner_inputs.provenance.native_phases:
            root = _Root(ref.root_id, cold.owner_inputs.artifact_roots[ref.root_id])
            value = root.read(ref.path, manifested=True)[0]
            if {"header", "history", "payload"} <= value.keys():
                native.append(_completed_phase(root, ref.path))
        assessments = accepted_roster_question_assessments(cold.owner_inputs)
        _verify_entry_source_coverage(cold.basis, cold.entries, native, library=cold.library,
            accepted_question_assessments=assessments)
        current_coverage = next(phase for phase in native if "qualified_question_assessments" in phase.packet)
        untouched = deepcopy(current_coverage.packet)
        for defect in ("verdict", "raw-question", "missing-context"):
            current_coverage.packet.clear()
            current_coverage.packet.update(deepcopy(untouched))
            if defect == "verdict":
                current_coverage.packet["qualified_question_assessments"][0]["independent_assessment"]["verdict"] = "reject"
            elif defect == "raw-question":
                current_coverage.packet["prior_source_questions"][0]["status"] = "resolved"
            else:
                current_coverage.packet.pop("qualified_question_assessments")
            with pytest.raises(ValueError):
                _verify_entry_source_coverage(cold.basis, cold.entries, native, library=cold.library,
                    accepted_question_assessments=assessments)
        current_coverage.packet.clear()
        current_coverage.packet.update(untouched)
        from datetime import datetime, timedelta

        independent_ref = cold.entries.source_packet["roster_question_relevance"]["independent_assessment"]
        independent_phase = next(phase for phase in native if phase.root.root_id == independent_ref["root_id"]
            and phase.path == independent_ref["path"])
        before_created = independent_phase.artifact["header"]["created_at"]
        independent_phase.artifact["header"]["created_at"] = (
            datetime.fromisoformat(current_coverage.artifact["header"]["created_at"]) + timedelta(seconds=1)).isoformat()
        try:
            with pytest.raises(ValueError, match="qualified question context or chronology"):
                _verify_entry_source_coverage(cold.basis, cold.entries, native, library=cold.library,
                    accepted_question_assessments=assessments)
        finally:
            independent_phase.artifact["header"]["created_at"] = before_created
    assert "submit_cast_research" not in runner.calls and "submit_roster_floor" not in runner.calls
    assert (parent.directory / "run-manifest.json").read_bytes() == parent_manifest_before
    assert parent.ledger.path.read_bytes()==original_ledger_bytes
    after_ledger = json.loads(campaign.read_bytes())
    assert all(after_ledger["operations"][key] == value for key,value in original_operations.items())
    runtime = json.loads((output / "runtime-state.json").read_bytes())
    assert runtime["deadline"] == request.execution.absolute_deadline_unix
    if technical_retry:
        preserved_failure()
    from pipeline.research.guide_question_dependencies import qualify_roster_question_relevance

    for defect in ("independent-producer", "predecessor", "question", "functional-row"):
        changed = deepcopy(cold.entries)
        receipt = changed.source_packet["roster_question_relevance"]
        if defect == "independent-producer":
            receipt["independent_assessment"] = receipt["owner_assessment"]
        elif defect == "predecessor":
            receipt["predecessor_entries"]["raw_sha256"] = "0" * 64
        elif defect == "question":
            next(q for q in changed.source_questions if q.key == scope.question_key).material = False
        else:
            changed.cast.required_roster_keys.append(scope.row_key)
        with pytest.raises(ValueError):
            qualify_roster_question_relevance(changed,roots=cold.owner_inputs.artifact_roots,
                native_origins=cold.owner_inputs.provenance.native_origins)


@pytest.mark.parametrize("defect", ["required", "mapped", "rank", "question-scope", "row-hash", "question-hash", "source-gap", "resolved", "no-meanings"])
def test_relevance_refuses_functional_or_changed_owner_scope(relevance_loaded, defect):

    loaded = relevance_loaded
    entries = deepcopy(loaded.entries)
    row = next(row for row in entries.cast.rows if row.proposal.observed_name == "Courier Quill")
    question = next(q for q in entries.source_questions if q.key == "clerk-local-presence")
    scope = RosterQuestionRelevanceScope(row_key=row.proposal.key, row_sha256=digest(row.model_dump(mode="json")),
        question_key=question.key,question_sha256=digest(question.model_dump(mode="json")),
        source_gap=entries.cast.gaps[0],source_gap_sha256=digest(entries.cast.gaps[0]))
    if defect == "required":
        entries.cast.required_roster_keys.append(row.proposal.key)
    elif defect == "mapped":
        row.actor_ids.append(entries.cast.actors[0].id)
        scope.row_sha256=digest(row.model_dump(mode="json"))
    elif defect == "rank":
        row.proposal.classification="boss"
        scope.row_sha256=digest(row.model_dump(mode="json"))
    elif defect == "question-scope":
        question.affected_keys.append(entries.cast.actors[0].id)
        scope.question_sha256=digest(question.model_dump(mode="json"))
    elif defect == "row-hash":
        scope.row_sha256="0"*64
    elif defect == "question-hash":
        scope.question_sha256="0"*64
    elif defect == "source-gap":
        scope.source_gap="An unrelated question"
    elif defect == "resolved":
        question.status="resolved"
        scope.question_sha256=digest(question.model_dump(mode="json"))
    else:
        entries.cast.inventory.actors=[]
    with pytest.raises(ValueError):
        roster_question_relevance_context(entries,scope)


def test_valid_independent_rejection_settles_once_without_acceptance(relevance_loaded, tmp_path, correction):
    from test_guide_correction_entries import FakeRun

    from pipeline.research.guide_correction_entries import run_roster_question_relevance
    from pipeline.research.guide_decision_context import build_decision_context
    from pipeline.research.guide_owner_inputs import owner_state
    from pipeline.research.guide_question_dependencies import (
        IndependentQuestionAssessment,
        OwnerQuestionAssessment,
    )

    loaded = relevance_loaded
    row = next(row for row in loaded.entries.cast.rows if row.proposal.observed_name == "Courier Quill")
    question = next(q for q in loaded.entries.source_questions if q.key == "clerk-local-presence")
    scope = RosterQuestionRelevanceScope(row_key=row.proposal.key, row_sha256=digest(row.model_dump(mode="json")),
        question_key=question.key, question_sha256=digest(question.model_dump(mode="json")),
        source_gap=loaded.entries.cast.gaps[0], source_gap_sha256=digest(loaded.entries.cast.gaps[0]))
    raw = correction[0].model_dump(mode="json")
    context = build_decision_context(loaded, "entries").context
    raw.update(schema_version="guide_correction_request.v5", kind="roster_question_relevance", page_id=loaded.page_id,
        parent_run_id=loaded.parent_run_id, parent_manifest=loaded.parent_manifest.model_dump(mode="json"),
        correction_root_run_id=loaded.parent_run_id, root_manifest=loaded.parent_manifest.model_dump(mode="json"),
        sources=loaded.source_bindings.model_dump(mode="json"), depiction_key=loaded.depiction_key,
        parent_page_sha256=None, affected_keys=[loaded.page_id, scope.row_key], roster_relevance=scope.model_dump(mode="json"),
        allowed_mutations=[dict(target_key=loaded.page_id,field_name="gaps")],
        decision_context=context.model_dump(mode="json"), question_revisions={v.key:v.question_sha256 for v in context.owner_question_versions})
    request = GuideCorrectionRequestV5.model_validate_json(canonical_bytes(raw))
    before = digest(owner_state(loaded.entries))
    def owner(packet):
        scope_context = packet["roster_question_relevance_context"]
        return OwnerQuestionAssessment.model_validate_json(canonical_bytes(dict(
            question_ref=dict(owner="entries", key=question.key, question_sha256=scope.question_sha256),
            owner_id="source-owner", predecessor_assessment_sha256=None, disposition="precision_not_required",
            assessed_question=packet["current_question"], dependent_keys=[scope.row_key],
            evidence_ids=list(packet_original_records(packet)), retained_safe_meaning_keys=scope_context["retained_safe_meaning_keys"],
            reason="The source owner proposes optional precision without claiming an answer.")))
    def reject(packet):
        # A real model copies delivered bookkeeping. It cannot calculate a SHA256.
        assert packet["owner_assessment_sha256"] != packet["owner_assessment"]["question_ref"]["question_sha256"]
        return IndependentQuestionAssessment.model_validate_json(canonical_bytes(dict(
            owner_assessment_sha256=packet["owner_assessment_sha256"], assessor_id="independent-source", assessor_role="source",
            verdict="reject", evidence_ids=list(packet_original_records(packet)), retained_safe_meaning_keys=[],
            reason="The supplied evidence is insufficient for the proposed relevance judgment.")))
    run = FakeRun(tmp_path, loaded.library, {"correction-entry-relevance-owner":owner, "correction-entry-relevance-independent":reject})
    with pytest.raises(ValueError, match="roster_relevance_independent_source_rejected"):
        run_roster_question_relevance(run, loaded, request)
    assert [row[0] for row in run.calls] == ["correction-entry-relevance-owner", "correction-entry-relevance-independent"]
    assert all(not row[1] for row in run.calls)
    assert digest(owner_state(loaded.entries)) == before
