"""Planning can return before prose without replaying the accepted upstream owners."""
import json
import time
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import guide_catalog_fixture
import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.ai import codex_research_client
from pipeline.ai import config as ai_config
from pipeline.ai.config import AISettings
from pipeline.ai.research_tokens import CodexTokenEstimate
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_correction_contracts import (
    GuideCorrectionRequestV6,
    GuideProseCorrectionRequestV6,
    GuidePublicReassessmentRequestV6,
    parse_correction_request_json,
    validate_correction_request,
)
from pipeline.research.guide_correction_inputs import (
    load_parent_inputs,
    prewriting_planning_checkpoint,
)
from pipeline.research.guide_corrections import execute_guide_correction, execution_profile
from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation
from pipeline.research.results import read_research_result
from pipeline.research.runtime import canonical_bytes, digest


class StoppedPlanner(StoryPrefixQualityRunner):
    mode = "failed"

    def response(self, prompt):
        if prompt["enabled_actions"][-1]["name"] == "submit_guide_plan" and self.mode == "failed":
            prompt = deepcopy(prompt)
            prompt["conversation"] = [row for row in prompt["conversation"] if not (
                row.get("type") == "function_call_output" and "Duplicate planned chapter ID" in row.get("output", ""))]
        result = super().response(prompt)
        if result["name"] == "submit_guide_plan":
            if self.mode == "failed":
                result["arguments"]["chapters"].append(deepcopy(result["arguments"]["chapters"][0]))
            else:
                packet = json.loads(prompt["conversation"][0]["content"])
                result["arguments"]["source_gap_requests"] = [{"key": "planning-premise",
                    "requested_owner": "basis", "question": "Does the optional method need a separate account?",
                    "affected_keys": [packet["guide_selection"]["page_id"]], "evidence_ids": [],
                    "next_source_or_null": None, "reason": "The original plan assumed this extra precision was necessary."}]
        return result


@pytest.fixture(scope="module", params=["failed", "unready"])
def planning_parent(tmp_path_factory, request):
    patch = pytest.MonkeyPatch()
    base = tmp_path_factory.mktemp("planning-parent-" + request.param)
    campaigns = base / "campaigns"
    original = guide_catalog_fixture.run_guide_preview
    runner_type = type("StoppedPlanningRunner", (StoppedPlanner,), {"mode": request.param})
    patch.setattr(guide_catalog_fixture, "CodexCampaignLedger", lambda _path, campaign_id, **kwargs:
        CodexCampaignLedger(campaigns / (campaign_id + ".json"), campaign_id, **kwargs))
    patch.setattr(guide_catalog_fixture, "PairRunner", runner_type)
    patch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *args, **kwargs:
        original(*args, **{**kwargs, "quality_contract": "guide_quality.v1"}))
    if request.param == "unready":
        from pipeline.research.stage import _Run

        phase = _Run.phase

        def stop_before_components(run, subject, name, *args, **kwargs):
            if name.startswith(("guide-caption-observations", "guide-body-")):
                raise OSError("Known fixture stop after the unready plan, before any component")
            return phase(run, subject, name, *args, **kwargs)

        patch.setattr(_Run, "phase", stop_before_components)
    try:
        parent = guide_catalog_fixture.complete_pair(base / "parent", patch)
        parent.ledger.close_run(parent.directory.name, "incomplete")
        assert not parent.report["complete"], parent.report
        loaded = load_parent_inputs(parent.directory, "zone-grove", seed_root=base / "seed")
        scope, public = prewriting_planning_checkpoint(loaded)
        assert (scope.failed_plan is not None) == (request.param == "failed")
        assert public.selection.independent_assessment.disposition == "pass"
        return SimpleNamespace(directory=parent.directory, ledger=parent.ledger, loaded=loaded,
            executable=parent.directory.parent / "codex.exe", campaigns=campaigns)
    finally:
        patch.undo()


def request_for(parent, tmp_path, monkeypatch, correction, *, owner="planning"):
    from guide_catalog_fixture import mock_fresh_aag_clients

    mock_fresh_aag_clients(tmp_path, monkeypatch)
    loaded = parent.loaded
    runner = StoryPrefixQualityRunner()
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(parent.executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client, "QUALIFIED_CLI_SHA256", sha256(parent.executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=parent.executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=parent.executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model))
    ledger = json.loads(parent.ledger.path.read_bytes())
    snapshot = loaded.correction_snapshot(owner, campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"])
    raw = correction[0].model_dump(mode="json")
    auth = tmp_path / "authority"

    def record(name, value):
        return save_binding(auth, name, value).model_copy(update={"root_id": "authorization"}).model_dump(mode="json")

    artifact = ((snapshot.planning_scope.failed_plan or snapshot.planning_scope.plan_proposal)
        if owner == "planning" else snapshot.prose_scope.review if owner == "prose" else snapshot.public_reassessment.prior_assessment)
    targets = list(snapshot.prose_scope.body_fields) if owner == "prose" else [loaded.page_id]
    page_hash = snapshot.page_sha256 if owner == "prose" else None
    raw["justification"].update(kind="deterministic_functional_gap", required_owner=owner,
        target_keys=targets, original_evidence_ids=[], original_artifacts=[artifact.model_dump(mode="json")],
        explanation="The exact stopped planning checkpoint needs its own fresh bounded normal planner.")
    raw["adjudication"].update(required_owner=owner, target_keys=targets,
        justification_sha256=digest(raw["justification"]), parent_manifest_raw_sha256=loaded.parent_manifest.raw_sha256,
        page_id=loaded.page_id, page_sha256=page_hash, source_bindings_sha256=digest(loaded.source_bindings.model_dump(mode="json")),
        original_evidence_ids=[], reason="Independent fixture review authorizes only planning and downstream work.")
    config = json.loads((parent.directory / "run-manifest.json").read_bytes())["frozen"]["configuration"]
    child_id = "research-codex-planning-return"
    allocation = entry_prefix_allocation(loaded, parent.ledger.path, child_run_id=child_id)
    config.update(allocation["remaining"])
    mutable = {(loaded.page_id, "plan_proposal"), (loaded.page_id, "prepared_plan")}
    raw.update(schema_version="guide_correction_request.v6", owner="planning", kind="planning_reconsideration",
        parent_run_id=loaded.parent_run_id, parent_manifest=loaded.parent_manifest.model_dump(mode="json"),
        correction_root_run_id=loaded.parent_run_id, root_manifest=loaded.parent_manifest.model_dump(mode="json"),
        page_id=loaded.page_id, depiction_key=loaded.depiction_key, parent_page_sha256=None,
        affected_keys=[loaded.page_id], allowed_mutations=[dict(target_key=k, field_name=f) for k, f in sorted(mutable)],
        preserved_records=[dict(target_key=k, field_name=f, canonical_sha256=h)
            for (k, f), h in snapshot.record_hashes.items() if (k, f) not in mutable],
        question_revisions=dict(snapshot.question_revisions), inputs=[r.model_dump(mode="json") for r in loaded.artifact_roles],
        sources=loaded.source_bindings.model_dump(mode="json"), planning_scope=(snapshot.planning_scope.model_dump(mode="json")
            if snapshot.planning_scope else None),
        required_checks=["owner_validation", "source_qualification", "selection_finalization", "plan_finalization",
            "draft_preservation", "link_compilation", "source_review", "distinct_view_reader_reviews", "publication_scope"],
        justification_artifact=record("justification.json", raw["justification"]),
        adjudication_artifact=record("adjudication.json", raw["adjudication"]))
    raw["execution"].update(child_run_id=child_id, output_path=str(tmp_path / child_id),
        campaign_id=ledger["campaign_id"], campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"],
        configuration=config, profile=execution_profile(client).model_dump(mode="json"), absolute_deadline_unix=time.time() + 600)
    model = GuideCorrectionRequestV6
    if owner == "public_selection":
        raw.pop("planning_scope")
        raw.update(owner=owner, kind="public_selection_reassessment",
            public_reassessment=snapshot.public_reassessment.model_dump(mode="json"),
            allowed_mutations=[dict(target_key=loaded.page_id, field_name="public_selection")],
            preserved_records=[dict(target_key=k, field_name=f, canonical_sha256=h)
                for (k, f), h in snapshot.record_hashes.items()])
        raw["execution"]["absolute_deadline_unix"] = snapshot.public_reassessment.absolute_deadline_unix
        model = GuidePublicReassessmentRequestV6
    if owner == "prose":
        raw.pop("planning_scope")
        raw.update(owner=owner, kind="prose_reconsideration", affected_keys=targets, parent_page_sha256=page_hash,
            prose_scope=snapshot.prose_scope.model_dump(mode="json"),
            allowed_mutations=[dict(target_key=field, field_name="prose") for field in targets],
            preserved_records=[dict(target_key=k, field_name=f, canonical_sha256=h)
                for (k, f), h in snapshot.record_hashes.items() if (k, f) not in {(field, "prose") for field in targets}])
        model = GuideProseCorrectionRequestV6
    request = model.model_validate_json(canonical_bytes(raw))
    path = auth / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    return request, path, settings, runner, snapshot


def test_planning_owner_runs_only_planner_components_reviews_and_cold_reopens(planning_parent, tmp_path, monkeypatch, correction):
    parent = planning_parent
    request, path, settings, runner, _ = request_for(parent, tmp_path, monkeypatch, correction)
    before = (parent.directory / "run-manifest.json").read_bytes()
    operations = deepcopy(json.loads(parent.ledger.path.read_bytes())["operations"])
    result = execute_guide_correction(path, parent.directory, tmp_path / "execution-seed", settings=settings,
        campaign_root=parent.campaigns)
    assert result.complete, result.report
    assert runner.calls[0] == "submit_guide_plan"
    assert not {"submit_public_selection", "submit_public_selection_check", "submit_entry_sources",
        "submit_guide_selection", "submit_story_decisions", "submit_cast"} & set(runner.calls)
    output = tmp_path / request.execution.child_run_id
    assert read_research_result(output).complete
    cold = load_parent_inputs(output, parent.loaded.page_id, seed_root=tmp_path / "cold")
    assert cold.entries == parent.loaded.entries and cold.selection == parent.loaded.selection
    assert cold.basis == parent.loaded.basis
    assert cold.prepared_draft is not None
    successor = json.loads((output / "correction/successor.json").read_bytes())
    assert successor["schema_version"] == "guide_decision_successor.v2" and successor["owner"] == "planning"
    assert {r["field_name"] for r in successor["changes"]} <= {"plan_proposal", "prepared_plan"}
    assert before == (parent.directory / "run-manifest.json").read_bytes()
    after = json.loads(parent.ledger.path.read_bytes())["operations"]
    assert all(after[k] == v for k, v in operations.items())
    with pytest.raises(ValueError, match="cannot_discard_authoring"):
        prewriting_planning_checkpoint(cold)


@pytest.mark.parametrize("fault", ["public", "prior", "owner_disguise", "mutation", "component_page", "turns"])
def test_planning_scope_changes_refuse_before_dispatch(planning_parent, tmp_path, monkeypatch, correction, fault):
    request, _, _, runner, snapshot = request_for(planning_parent, tmp_path, monkeypatch, correction)
    raw = request.model_dump(mode="json")
    if fault == "public":
        raw["planning_scope"]["public_selection"]["raw_sha256"] = "0" * 64
    elif fault == "prior":
        key = "failed_plan" if raw["planning_scope"]["failed_plan"] else "plan_proposal"
        raw["planning_scope"][key]["raw_sha256"] = "0" * 64
    elif fault == "owner_disguise":
        raw["schema_version"] = "guide_correction_request.v4"
    elif fault == "mutation":
        raw["allowed_mutations"][0]["field_name"] = "entries"
    elif fault == "component_page":
        raw["parent_page_sha256"] = "a" * 64
    else:
        raw["planning_scope"]["max_plan_turns"] = 5
    before = planning_parent.ledger.path.read_bytes()
    with pytest.raises(ValueError):
        changed = parse_correction_request_json(canonical_bytes(raw))
        validate_correction_request(changed, roots={**planning_parent.loaded.artifact_roots, "authorization": tmp_path / "authority"},
            snapshot=snapshot, now_unix=time.time())
    assert not runner.calls and before == planning_parent.ledger.path.read_bytes()


def test_fresh_valid_but_unready_planner_cannot_accept_owner(tmp_path_factory, tmp_path, monkeypatch, correction):
    planning_parent = globals()["planning_parent"].__wrapped__(tmp_path_factory, SimpleNamespace(param="failed"))
    request, path, settings, _, _ = request_for(planning_parent, tmp_path, monkeypatch, correction)
    runner = StoppedPlanner()
    runner.mode = "unready"
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    result = execute_guide_correction(path, planning_parent.directory, tmp_path / "execution-seed", settings=settings,
        campaign_root=planning_parent.campaigns)
    assert not result.complete
    output = tmp_path / request.execution.child_run_id
    assert (output / "editorial/zone-grove/guide-plan-0.json").is_file()
    successor = json.loads((output / "correction/successor.json").read_bytes())
    assert successor["owner_decision"] == "blocked" and successor["selected_result"] == "parent"
    checks = {row["check"]: row["status"] for row in successor["checks"]}
    assert checks["owner_validation"] == checks["plan_finalization"] == "failed"
