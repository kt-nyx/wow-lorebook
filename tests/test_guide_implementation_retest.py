"""One manual implementation retest preserves the first claim and spent limits."""

import json
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_runtime import admission

from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    GuideArtifactBinding,
    GuideDecisionSuccessor,
)
from pipeline.research.guide_correction_runtime import (
    ImplementationRetestAuthority,
    ImplementationRetestDiagnosis,
    claim_correction,
    implementation_retest_accounting,
    qualify_implementation_retest,
)
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, correction):
    old, _, _ = correction
    campaign = tmp_path / "campaign/shared.json"
    old_claim = claim_correction(old, admission(correction), campaign_path=campaign,
        execution_record={"native": "original"}, now_unix=1000)
    child = admission(correction).canonical_output_path
    policy_root = tmp_path / "policy"
    roots = {"original-child": child, "original-claim": old_claim.path.parent, "policy": policy_root}
    def save(root_id, path, value):
        target = roots[root_id] / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(canonical_bytes(value))
        return binding(root_id, path)
    def binding(root_id, path):
        raw = (roots[root_id] / path).read_bytes()
        return GuideArtifactBinding(root_id=root_id, path=path, raw_sha256=sha256(raw).hexdigest(),
            canonical_payload_sha256=digest(json.loads(raw)))
    frozen = {"run_id": old.execution.child_run_id, "configuration": old.execution.configuration,
        "guide_correction_lineage": {"claim_sha256": digest(old_claim.payload)}}
    frozen_hash = digest(frozen)
    role = old.page_id + "-research"
    op_id = "source-1"
    request = {"run_id": old.execution.child_run_id, "operation_id": op_id, "role": role}
    fp = digest(request)
    native = tuple(save("original-child", f"model-operations/{op_id}/{name}", value) for name, value in (
        ("codex-request.json", request), ("codex-dispatch.json", {"request_fingerprint": fp}),
        ("codex-response-receipt.json", {"request_fingerprint": fp, "returncode": 0, "redacted": False}),
        ("codex-normalized-turn.json", {"status": "completed"})))
    ledger = {"schema_version": "codex_subscription_ledger.v1", "campaign_id": old.execution.campaign_id,
        "max_calls": old.execution.campaign_max_calls, "max_tokens": old.execution.campaign_max_tokens,
        "runs": {old.execution.child_run_id: {"status": "incomplete",
            "max_calls": old.execution.configuration["codex_run_max_calls"],
            "max_tokens": old.execution.configuration["codex_run_max_tokens"]}},
        "operations": {old.execution.child_run_id + "/" + op_id: {"id": op_id, "run": old.execution.child_run_id,
            "status": "completed", "fingerprint": fp, "role": role, "input_tokens": 80, "output_tokens": 20,
            "reserved_tokens": 500}}}
    campaign.parent.mkdir(exist_ok=True)
    campaign.write_bytes(canonical_bytes(ledger))
    limits = {old.page_id + "-" + name: old.execution.configuration[field] for name, field in (
        ("research", "research_turns"), ("boundary", "boundary_turns"), ("writer", "writer_turns"),
        ("review", "review_turns"), ("revisits", "max_revisits"), ("direct-review", "review_turns"))}
    limits[old.page_id + "-direct-writer"] = 2
    runtime = save("original-child", "runtime-state.json", {"state": "incomplete", "configuration_hash": frozen_hash,
        "deadline": old.execution.absolute_deadline_unix, "limits": limits,
        "counters": {role: 1}, "counted_operations": {role: [op_id]}})
    successor_value = GuideDecisionSuccessor(request_sha256=digest(old.model_dump(mode="json")),
        import_specification_sha256=digest("import"), parent_run_id=old.parent_run_id,
        correction_root_run_id=old.correction_root_run_id, child_run_id=old.execution.child_run_id,
        page_id=old.page_id, owner=old.owner, kind=old.kind, owner_decision="blocked", selected_result="parent",
        changes=(), preserved_records=old.preserved_records, source_additions=(), reuse_receipts=(),
        output_artifacts=(), checks=(), prose_changed=False, binding_only_revalidation=False)
    successor = save("original-child", "correction/successor.json", successor_value.model_dump(mode="json"))
    report = save("original-child", "guide-report.json", {"complete": False, "status": "incomplete",
        "run_id": old.execution.child_run_id, "frozen_digest": frozen_hash, "lineage": frozen["guide_correction_lineage"],
        "source_view_digest": old.sources.reader_view_sha256, "pages": {old.page_id: {"status": "incomplete"}}})
    failure = save("original-child", "editorial/owner-failed.json", {"source_view_digest": old.sources.reader_view_sha256,
        "frozen_digest": frozen_hash, "stop_kind": "phase_allowance", "last_error": "Exact retained target absent."})
    source = (save("original-child", "sources/action-state.json", {"attempts": 1}),
        save("original-child", "sources/results/read-1.json", {"status": "completed", "request": {"name": "read_source"},
            "fingerprint": digest({"name": "read_source"}), "result": {"original": "unchanged"},
            "result_hash": digest({"original": "unchanged"})}))
    manifest = save("original-child", "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": frozen_hash, "artifacts": {failure.path: failure.raw_sha256, successor.path: successor.raw_sha256}})
    config = {**old.execution.configuration, "codex_run_max_calls": old.execution.configuration["codex_run_max_calls"] - 1,
        "codex_run_max_tokens": old.execution.configuration["codex_run_max_tokens"] - 100,
        "source_max_actions": old.execution.configuration["source_max_actions"] - 1}
    new = old.model_copy(update={"execution": old.execution.model_copy(update={"child_run_id": "research-codex-retest",
        "output_path": str(tmp_path / "research-codex-retest"), "configuration": config,
        "profile": old.execution.profile.model_copy(update={"code_sha256": digest("reviewed implementation")})})})
    policy = save("policy", "policy.json", {"decision": "One exact reviewed implementation retest."})
    review = save("policy", "review.json", {"independent": "accepted reviewed implementation change"})
    diagnosis = ImplementationRetestDiagnosis(implementer_id="implementer", reviewer_id="independent-reviewer",
        disposition="accepted", original_claim_sha256=binding("original-claim", "claim.json").raw_sha256,
        terminal_failure_sha256=failure.raw_sha256, previous_code_sha256=old.execution.profile.code_sha256,
        reviewed_code_sha256=new.execution.profile.code_sha256, policy_raw_sha256=policy.raw_sha256,
        review_artifacts=(review,), reason="A host reference projection omitted retained valid targets.")
    authority = ImplementationRetestAuthority(policy=policy,
        diagnosis=save("policy", "diagnosis.json", diagnosis.model_dump(mode="json")),
        original_claim=binding("original-claim", "claim.json"), original_request=binding("original-claim", "request.json"),
        terminal_manifest=manifest, terminal_runtime=runtime, terminal_successor=successor, terminal_report=report,
        terminal_failure=failure, source_artifacts=source, native_artifacts=native,
        original_accounting_sha256=digest(implementation_retest_accounting(campaign, old.execution.child_run_id)),
        new_request_sha256=digest(new.model_dump(mode="json")))
    return SimpleNamespace(old=old, new=new, authority=authority, roots=roots, campaign=campaign, old_claim=old_claim,
        ledger=ledger, save=save, binding=binding, runtime=runtime, successor=successor, report=report, config=config,
        role=role, admission=lambda request: admission(correction, request))


def qualify(f):
    return qualify_implementation_retest(f.authority, request=f.new, campaign_path=f.campaign, roots=f.roots, now_unix=1100)


def test_one_recorded_retest_subtracts_usage_and_preserves_default_claim(tmp_path, correction):
    f = fixture(tmp_path, correction)
    original = {p: p.read_bytes() for root in (f.roots["original-child"], f.old_claim.path.parent)
                for p in root.rglob("*") if p.is_file()}
    token = qualify(f)
    assert token.metadata["used_calls"] == 1 and token.metadata["used_tokens"] == 100
    assert token.metadata["used_source_actions"] == 1
    assert token.remaining_role_limits[f.role] == f.old.execution.configuration["research_turns"] - 1
    with pytest.raises(CorrectionContractProblem, match="already_claimed"):
        claim_correction(f.new, f.admission(f.new), campaign_path=f.campaign, execution_record={}, now_unix=1100)
    retest = claim_correction(f.new, f.admission(f.new), campaign_path=f.campaign, execution_record={},
        retest_authority=token, now_unix=1100)
    assert retest.path.parent == f.old_claim.path.parent / "implementation-retest"
    assert retest.bootstrap().remaining_role_limits == token.remaining_role_limits
    assert retest.bootstrap().absolute_deadline_unix == f.old.execution.absolute_deadline_unix
    assert all(p.read_bytes() == raw for p, raw in original.items())
    assert claim_correction(f.new, f.admission(f.new), campaign_path=f.campaign, execution_record={},
        retest_authority=token, now_unix=1200) == retest


@pytest.mark.parametrize("change", ["budget", "source-budget", "scope", "deadline", "model", "prompts", "no-code-change"])
def test_reviewed_authority_cannot_broaden_request_or_restore_limits(tmp_path, correction, change):
    f = fixture(tmp_path, correction)
    if change in {"budget", "source-budget"}:
        config = dict(f.new.execution.configuration)
        key = "codex_run_max_calls" if change == "budget" else "source_max_actions"
        config[key] = f.old.execution.configuration[key]
        f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"configuration": config})})
    elif change == "scope":
        f.new = f.new.model_copy(update={"affected_keys": (*f.new.affected_keys, "unrelated")})
    elif change == "deadline":
        f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"absolute_deadline_unix": 1550.0})})
    else:
        profile = f.new.execution.profile.model_copy(update={
            "model" if change == "model" else "prompts_sha256" if change == "prompts" else "code_sha256":
            "different-model" if change == "model" else digest("different prompts") if change == "prompts" else f.old.execution.profile.code_sha256})
        f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"profile": profile})})
    f.authority = f.authority.model_copy(update={"new_request_sha256": digest(f.new.model_dump(mode="json"))})
    with pytest.raises(CorrectionContractProblem):
        qualify(f)


@pytest.mark.parametrize("change", ["accepted-owner", "manuscript", "unknown-operation", "runtime-count", "source-journal", "diagnosis"])
def test_failed_run_and_independent_review_must_still_be_exact(tmp_path, correction, change):
    f = fixture(tmp_path, correction)
    if change == "unknown-operation":
        next(iter(f.ledger["operations"].values()))["status"] = "outcome_unknown"
        f.campaign.write_bytes(canonical_bytes(f.ledger))
        f.authority = f.authority.model_copy(update={"original_accounting_sha256": digest(implementation_retest_accounting(f.campaign, f.old.execution.child_run_id))})
    else:
        field = {"accepted-owner": "terminal_successor", "manuscript": "terminal_report", "runtime-count": "terminal_runtime",
                 "source-journal": "source_artifacts", "diagnosis": "diagnosis"}[change]
        ref = f.authority.source_artifacts[-1] if change == "source-journal" else getattr(f.authority, field)
        path = f.roots[ref.root_id] / ref.path
        value = json.loads(path.read_bytes())
        if change == "accepted-owner":
            value["owner_decision"] = "accepted"
        elif change == "manuscript":
            value["pages"][f.old.page_id]["page"] = "guides/page.json"
        elif change == "runtime-count":
            value["counters"][f.role] += 1
        elif change == "source-journal":
            value["status"] = "dispatching"
        else:
            value["reviewer_id"] = value["implementer_id"]
        path.write_bytes(canonical_bytes(value))
        changed = f.binding(ref.root_id, ref.path)
        if change == "source-journal":
            f.authority = f.authority.model_copy(update={"source_artifacts": (*f.authority.source_artifacts[:-1], changed)})
        else:
            f.authority = f.authority.model_copy(update={field: changed})
    with pytest.raises(ValueError):
        qualify(f)


def test_second_child_or_mutated_qualified_token_cannot_reclaim_manual_slot(tmp_path, correction):
    f = fixture(tmp_path, correction)
    token = qualify(f)
    claim_correction(f.new, f.admission(f.new), campaign_path=f.campaign, execution_record={}, retest_authority=token, now_unix=1100)
    altered = replace(token, metadata={**token.metadata, "used_calls": 0})
    with pytest.raises(CorrectionContractProblem, match="qualified_context_changed"):
        claim_correction(f.new, f.admission(f.new), campaign_path=f.campaign, execution_record={}, retest_authority=altered, now_unix=1100)
    f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={
        "child_run_id": "research-codex-second-retest", "output_path": str(tmp_path / "research-codex-second-retest")})})
    f.authority = f.authority.model_copy(update={"new_request_sha256": digest(f.new.model_dump(mode="json"))})
    with pytest.raises(CorrectionContractProblem, match="already_claimed"):
        claim_correction(f.new, f.admission(f.new), campaign_path=f.campaign, execution_record={}, retest_authority=qualify(f), now_unix=1100)


def test_parsed_authority_alone_is_not_host_qualification(tmp_path, correction):
    f = fixture(tmp_path, correction)
    with pytest.raises(CorrectionContractProblem, match="qualified_authority"):
        claim_correction(f.new, f.admission(f.new), campaign_path=f.campaign, execution_record={},
            retest_authority=f.authority, now_unix=1100)


def test_unresolved_campaign_blocks_even_if_failed_child_is_known(tmp_path, correction):
    f = fixture(tmp_path, correction)
    f.ledger["blocked"] = {"reason": "unresolved native dispatch"}
    f.campaign.write_bytes(canonical_bytes(f.ledger))
    with pytest.raises(CorrectionContractProblem, match="campaign_unresolved"):
        qualify(f)


def test_http_attempts_are_subtracted_without_copying_old_operations(tmp_path, correction):
    f = fixture(tmp_path, correction)
    state = f.save("original-child", "sources/http-budget/state.json", {"attempts": 2})
    config = {**f.config, "source_max_attempts": f.old.execution.configuration["source_max_attempts"] - 2}
    f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"configuration": config})})
    f.authority = f.authority.model_copy(update={"source_artifacts": (*f.authority.source_artifacts, state),
        "new_request_sha256": digest(f.new.model_dump(mode="json"))})
    token = qualify(f)
    assert token.metadata["used_source_attempts"] == 2
    assert token.metadata["remaining_caps"]["source_max_attempts"] == config["source_max_attempts"]
    assert not __import__("pathlib").Path(f.new.execution.output_path).exists()


def test_completed_operation_cannot_move_to_another_role_to_restore_allowance(tmp_path, correction):
    f = fixture(tmp_path, correction)
    value = json.loads((f.roots["original-child"] / "runtime-state.json").read_bytes())
    target = f.old.page_id + "-boundary"
    value["counted_operations"][target] = value["counted_operations"].pop(f.role)
    value["counters"][target] = value["counters"].pop(f.role)
    binding = f.save("original-child", "runtime-state.json", value)
    f.authority = f.authority.model_copy(update={"terminal_runtime": binding})
    with pytest.raises(CorrectionContractProblem, match="runtime_accounting_changed"):
        qualify(f)


@pytest.mark.parametrize("location", ["original-child", "original-claim", "policy", "ancestor"])
def test_retest_output_cannot_contain_or_overwrite_any_retained_root(tmp_path, correction, location):
    f = fixture(tmp_path, correction)
    output = tmp_path if location == "ancestor" else f.roots[location] / "research-codex-retest"
    f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"output_path": str(output)})})
    f.authority = f.authority.model_copy(update={"new_request_sha256": digest(f.new.model_dump(mode="json"))})
    with pytest.raises(CorrectionContractProblem, match="output_overlaps_retained_inputs"):
        qualify(f)


def test_same_campaign_identifier_cannot_select_a_copied_ledger_and_admission(tmp_path, correction):
    import shutil

    f = fixture(tmp_path, correction)
    copied = tmp_path / "other-campaign" / f.campaign.name
    copied.parent.mkdir()
    copied.write_bytes(f.campaign.read_bytes())
    relative = f.old_claim.path.parent.relative_to(f.campaign.parent)
    shutil.copytree(f.old_claim.path.parent, copied.parent / relative)
    f.roots["original-claim"] = copied.parent / relative
    f.campaign = copied
    with pytest.raises(CorrectionContractProblem, match="original_claim_changed"):
        qualify(f)
