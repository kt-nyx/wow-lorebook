"""Real old-code zero-dispatch failure, then actual new-code retest and cold load.

Only the external Codex process is fictional. The old failure runs the unchanged
C06 runtime in a separate interpreter, so the implementation change is real.
"""
from __future__ import annotations

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from pipeline.research.runtime import canonical_bytes, digest


def test_old_code_failure_then_source_free_original_owner_retest_cold_loads(tmp_path, monkeypatch):
    from story_reconciliation_fixture import ReconciliationRunner
    from test_c04_map_only_independent import exact_files
    from test_guide_correction_contracts import save_binding

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_correction_contracts import (
        GuideArtifactBinding,
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_correction_runtime import (
        ImplementationRetestAuthority,
        ImplementationRetestDiagnosis,
        OriginalOwnerStoryRetestPolicy,
        _claim_directory,
        implementation_retest_accounting,
        qualify_implementation_retest,
        shared_original_correction_allocation,
    )
    from pipeline.research.guide_corrections import execute_guide_correction, execution_profile
    from pipeline.research.results import read_research_result

    old_runtime = next((parent / relative for parent in Path(__file__).resolve().parents
        for relative in ("candidate-06", "artifacts/story-guide-editorial-20261129/candidate-06")
        if (parent / relative / "pipeline").is_dir()), None)
    if old_runtime is None:
        pytest.skip("The preserved unchanged C06 runtime is absent from this checkout")
    tests = Path(__file__).resolve().parent
    work = tmp_path / "case"
    work.mkdir()
    script = r"""
import json,sys,time
from pathlib import Path
sys.path[:0]=[sys.argv[2],sys.argv[3]]
import pytest
import story_reconciliation_fixture as fixture
from test_c07_accepted_question_baseline import LaterMapAssessment
from test_guide_correction_contracts import correction
from pipeline.research.guide_corrections import execute_guide_correction
from pipeline.research.runtime import canonical_bytes
work=Path(sys.argv[1]); patch=pytest.MonkeyPatch()
patch.setattr(fixture,'MappedPairRunner',LaterMapAssessment)
parent=fixture.mapped_pair(work/'normal',patch)
assert parent.report['complete']
template=correction.__wrapped__(work/'template')[0]
f=fixture.correction_request(work,patch,parent,template)
f.request=f.request.model_copy(update={'execution':f.request.execution.model_copy(update={'absolute_deadline_unix':time.time()+600})})
f.path.write_bytes(canonical_bytes(f.request.model_dump(mode='json')))
result=execute_guide_correction(f.path,parent.directory,work/'failed-seed',settings=f.settings,campaign_root=f.campaign)
assert not result.report['complete'] and not f.runner.dispatches
stop=json.loads((f.child/'correction/stop.json').read_bytes())
assert stop['reason']=='Updated source assessment requires page questions correction authority'
(work/'old-case.json').write_bytes(canonical_bytes({'parent':str(parent.directory),'request':str(f.path),'failed_child':str(f.child),'campaign':str(f.campaign),'snapshot':f.loaded.owner_inputs.snapshot_sha256,'executable':str(f.settings.codex_executable)}))
"""
    old = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script, str(work), str(old_runtime), str(tests)],
        cwd=old_runtime, capture_output=True, text=True, timeout=180)
    assert old.returncode == 0, old.stderr[-5000:]
    saved = json.loads((work / "old-case.json").read_bytes())
    old_request = parse_correction_request_json(Path(saved["request"]).read_bytes())
    failed = Path(saved["failed_child"])
    parent = Path(saved["parent"])
    campaign = Path(saved["campaign"])
    campaign_path = campaign / (old_request.execution.campaign_id + ".json")
    old_bytes = exact_files(failed)
    parent_bytes = exact_files(parent)
    loaded = load_parent_inputs(parent, old_request.page_id, seed_root=work / "parent-seed")
    assert loaded.owner_inputs.snapshot_sha256 == saved["snapshot"]
    loaded.owner_inputs.validate()
    accounting = implementation_retest_accounting(campaign_path, failed.name)
    assert accounting["used_calls"] == accounting["used_tokens"] == 0
    assert not accounting["operations"]
    assert not (failed / "model-operations").exists()
    executable = Path(saved["executable"])
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    settings = AISettings(codex_executable=executable)
    runner = ReconciliationRunner(loaded)
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    ledger = codex_research_client.CodexCampaignLedger(campaign_path, old_request.execution.campaign_id,
        max_calls=old_request.execution.campaign_max_calls, max_tokens=old_request.execution.campaign_max_tokens, require_existing=True)
    client = codex_research_client.CodexResearchClient(ledger, executable=executable, model=settings.model,
        reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        max_input_tokens=old_request.execution.configuration["max_input_tokens"], max_output_tokens=old_request.execution.configuration["max_output_tokens"],
        input_counter=CodexTokenEstimate(settings.model))
    profile = execution_profile(client)
    assert profile.code_sha256 != old_request.execution.profile.code_sha256
    assert {k:v for k,v in profile.model_dump(mode="json").items() if k != "code_sha256"} == {
        k:v for k,v in old_request.execution.profile.model_dump(mode="json").items() if k != "code_sha256"}
    child = work / "research-codex-story-retest"
    allocation = shared_original_correction_allocation(loaded.owner_inputs, old_request, campaign_path)
    config = {**old_request.execution.configuration, **allocation["remaining"]}
    request = old_request.model_copy(update={"execution": old_request.execution.model_copy(update={
        "child_run_id": child.name, "output_path": str(child.resolve()), "configuration": config, "profile": profile})})
    authorization = Path(saved["request"]).parent
    roots = {**loaded.artifact_roots, "authorization": authorization, "implementation-retest": authorization,
        "original-attempt": failed, "original-admission": _claim_directory(campaign_path, old_request)}

    def bind(root_id, relative):
        raw = (roots[root_id] / relative).read_bytes()
        return GuideArtifactBinding(root_id=root_id, path=relative, raw_sha256=sha256(raw).hexdigest(),
            canonical_payload_sha256=digest(json.loads(raw)))

    def save(name, value):
        return save_binding(authorization, name, value).model_copy(update={"root_id": "implementation-retest"})

    approval = save("retest-owner.json", {"schema_version": "owner_cycle_design_authorization.v1",
        "scope": "current editorial/completeness/recovery cycle only", "publication_approval": False,
        "retained_restrictions": ["preserve evidence and accounting"]})
    policy = save("retest-policy.json", OriginalOwnerStoryRetestPolicy(owner_authorization=approval,
        accepted_owner_snapshot_sha256=loaded.owner_inputs.snapshot_sha256,
        source_bindings_sha256=digest(request.sources.model_dump(mode="json")),
        scope="original accepted complete owner; source-free V3 story-group reconciliation only; failed work is evidence/accounting only").model_dump(mode="json"))
    claim = bind("original-admission", "claim.json")
    failure = bind("original-attempt", "correction/stop.json")
    review = save("retest-review.json", {"reviewed": True, "actual_old_code": old_request.execution.profile.code_sha256,
        "actual_new_code": profile.code_sha256, "reason": "Exact accepted source revision is projected without new question authority."})
    diagnosis = save("retest-diagnosis.json", ImplementationRetestDiagnosis(implementer_id="baseline-author",
        reviewer_id="independent-fixture-reviewer", disposition="accepted", original_claim_sha256=claim.raw_sha256,
        terminal_failure_sha256=failure.raw_sha256, previous_code_sha256=old_request.execution.profile.code_sha256,
        reviewed_code_sha256=profile.code_sha256, policy_raw_sha256=policy.raw_sha256, review_artifacts=(review,),
        reason="Real unchanged C06 zero-dispatch failure; actual C07 exact accepted-question normalization.").model_dump(mode="json"))
    source_files = list((failed / "sources/results").glob("*.json"))
    source_files += [p for p in (failed / "sources/action-state.json", failed / "sources/http-budget/state.json",
        failed / "sources/acquisitions/state.json") if p.exists()]
    authority = ImplementationRetestAuthority(policy=policy, diagnosis=diagnosis, original_claim=claim,
        original_request=bind("original-admission", "request.json"), terminal_manifest=bind("original-attempt", "run-manifest.json"),
        terminal_runtime=bind("original-attempt", "runtime-state.json"), terminal_successor=bind("original-attempt", "correction/successor.json"),
        terminal_report=bind("original-attempt", "guide-report.json"), terminal_failure=failure,
        source_artifacts=tuple(bind("original-attempt", p.relative_to(failed).as_posix()) for p in source_files), native_artifacts=(),
        original_accounting_sha256=digest(accounting), new_request_sha256=digest(request.model_dump(mode="json")))
    token = qualify_implementation_retest(authority, request=request, campaign_path=campaign_path, roots=roots,
        original_owner=loaded.owner_inputs)
    assert token.metadata["original_accepted_owner_only"]["failed_source_authority_reused"] is False
    assert token.remaining_role_limits == allocation["remaining_role_limits"]
    assert token.metadata["absolute_deadline_unix"] == old_request.execution.absolute_deadline_unix
    authority_path = authorization / "retest-authority.json"
    authority_path.write_bytes(canonical_bytes(authority.model_dump(mode="json")))
    request_path = authorization / "retest-request.json"
    request_path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    result = execute_guide_correction(request_path, parent, work / "parent-seed", settings=settings,
        campaign_root=campaign, implementation_retest=authority_path)
    assert result.report["complete"], result.report
    assert not {"submit_entry_sources", "submit_entry_maps", "submit_guide_plan", "submit_guide_draft"} & set(runner.calls)
    assert read_research_result(child).report["complete"]
    cold = load_parent_inputs(child, old_request.page_id, seed_root=work / "cold-successor")
    cold.owner_inputs.validate()
    assert cold.entries.source_questions == loaded.entries.source_questions
    assert cold.library.source_view == loaded.library.source_view
    assert cold.entries.quests == loaded.entries.quests
    assert len(cold.selection.story_invitations) == len(loaded.selection.story_invitations) - 1
    assert exact_files(failed) == old_bytes
    assert exact_files(parent) == parent_bytes
    assert implementation_retest_accounting(campaign_path, failed.name) == accounting
