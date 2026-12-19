"""One reviewed continuation retains spent capacity and occupied predecessor slots."""
from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_cycle import fixture as cycle_fixture

from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    validate_correction_request,
)
from pipeline.research.guide_correction_cycle import (
    CONTINUATION_DIRECTORY,
    AuthorizedContinuationAuthority,
    AuthorizedContinuationReview,
    authorized_continuation_roots,
    qualify_authorized_continuation,
)
from pipeline.research.guide_correction_runtime import (
    claim_correction,
    implementation_retest_accounting,
    implementation_retest_roots,
)
from pipeline.research.runtime import digest


def fixture(tmp_path, correction):
    f = cycle_fixture(tmp_path, correction)
    original, snapshot, original_roots = correction
    f.roots.update(original_roots)
    manifest = json.loads((f.roots["original-child"] / "run-manifest.json").read_bytes())
    manifest["frozen"]["campaign_id"] = original.execution.campaign_id
    manifest["frozen_digest"] = digest(manifest["frozen"])
    runtime = json.loads((f.roots["original-child"] / "runtime-state.json").read_bytes())
    runtime["configuration_hash"] = manifest["frozen_digest"]
    f.runtime = f.save("original-child", "runtime-state.json", runtime)
    report = json.loads((f.roots["original-child"] / "guide-report.json").read_bytes())
    report["frozen_digest"] = manifest["frozen_digest"]
    f.report = f.save("original-child", "guide-report.json", report)
    manifest["artifacts"][f.report.path] = f.report.raw_sha256
    parent = f.save("original-child", "run-manifest.json", manifest)
    config = {**f.new.execution.configuration,
        "codex_run_max_calls": f.new.execution.configuration["codex_run_max_calls"] - 1,
        "codex_run_max_tokens": f.new.execution.configuration["codex_run_max_tokens"] - 100,
        "source_max_actions": f.new.execution.configuration["source_max_actions"] - 1}
    context = f.new.decision_context.model_copy(update={"parent_manifest": parent})
    adjudication = f.new.adjudication.model_copy(update={"parent_manifest_raw_sha256": parent.raw_sha256})
    f.new = f.new.model_copy(update={"parent_run_id": f.old.execution.child_run_id, "parent_manifest": parent,
        "decision_context": context, "adjudication": adjudication,
        "adjudication_artifact": f.save("policy", "new-adjudication.json", adjudication.model_dump(mode="json")),
        "execution": f.new.execution.model_copy(update={"configuration": config})})
    bundle = f.save("policy", "bundle.json", {"parent_manifest": parent.model_dump(mode="json")})
    policy = f.save("policy", "continuation-policy.json", {"one": "exact reviewed continuation"})
    authorization = f.save("policy", "continuation-authorization.json", {"owner": "one additional bounded attempt"})
    f.review_value = AuthorizedContinuationReview(implementer_id="implementer", reviewer_id="independent-reviewer",
        disposition="accepted", policy_raw_sha256=policy.raw_sha256, authorization_raw_sha256=authorization.raw_sha256,
        new_request_sha256=digest(f.new.model_dump(mode="json")), owner_input_bundle_raw_sha256=bundle.raw_sha256,
        reviewed_code_sha256=f.new.execution.profile.code_sha256, reason="New exact current-owner scope reviewed.")
    f.authority = AuthorizedContinuationAuthority(predecessor="original", policy=policy, authorization=authorization,
        review=f.save("policy", "continuation-review.json", f.review_value.model_dump(mode="json")),
        original_claim=f.binding("original-claim", "claim.json"), original_request=f.binding("original-claim", "request.json"),
        predecessor_claim=f.binding("original-claim", "claim.json"), predecessor_request=f.binding("original-claim", "request.json"),
        terminal_manifest=parent, terminal_runtime=f.runtime, terminal_report=f.report, terminal_successor=f.successor,
        owner_input_bundle=bundle, native_artifacts=tuple(f.binding("original-child", p.relative_to(f.roots["original-child"]).as_posix())
            for p in (f.roots["original-child"] / "model-operations").glob("*/*.json")),
        source_artifacts=tuple(f.binding("original-child", p.relative_to(f.roots["original-child"]).as_posix())
            for p in (f.roots["original-child"] / "sources").rglob("*.json")),
        accounting_sha256=digest(implementation_retest_accounting(f.campaign, f.old.execution.child_run_id)),
        new_request_sha256=digest(f.new.model_dump(mode="json")), max_calls=config["codex_run_max_calls"],
        max_tokens=config["codex_run_max_tokens"], duration_seconds=config["deadline_seconds"])
    f.roots.update(authorized_continuation_roots(f.roots["policy"] / "authority.json", f.campaign, f.new, predecessor="original"))
    f.snapshot = replace(snapshot, parent_run_id=f.new.parent_run_id, parent_manifest=parent,
        decision_context=context, question_revisions=f.new.question_revisions)
    f.admission = lambda request, token: validate_correction_request(request, roots=f.roots,
        snapshot=f.snapshot, now_unix=2000, authorized_continuation=token)
    return f


def qualify(f, now=2000):
    return qualify_authorized_continuation(f.authority, request=f.new, campaign_path=f.campaign, roots=f.roots, now_unix=now)


def refresh_review(f):
    f.review_value = f.review_value.model_copy(update={"new_request_sha256": digest(f.new.model_dump(mode="json"))})
    f.authority = f.authority.model_copy(update={"new_request_sha256": digest(f.new.model_dump(mode="json")),
        "review": f.save("policy", "continuation-review.json", f.review_value.model_dump(mode="json"))})


def test_exact_current_parent_continuation_claim_and_restart(tmp_path, correction):
    f = fixture(tmp_path, correction)
    before = {p: p.read_bytes() for root in (f.roots["original-child"], f.old_claim.path.parent)
        for p in root.rglob("*") if p.is_file()}
    campaign = f.campaign.read_bytes()
    with pytest.raises(CorrectionContractProblem, match="transaction_consumed"):
        f.admission(f.new, None)
    # A current-parent import may lift the original root into another explicit
    # namespace; its exact immutable bytes still own the occupied slot.
    f.roots["historical-root"] = f.roots[f.new.root_manifest.root_id]
    f.new = f.new.model_copy(update={"root_manifest": f.new.root_manifest.model_copy(update={"root_id": "historical-root"})})
    refresh_review(f)
    token = qualify(f)
    assert token.metadata["used_calls"] == 1 and token.metadata["used_tokens"] == 100
    assert token.metadata["remaining_role_limits"][f.role] == f.old.execution.configuration["research_turns"] - 1
    args = dict(campaign_path=f.campaign, execution_record={"native": "continuation"}, authorized_continuation=token)
    claim = claim_correction(f.new, f.admission(f.new, token), **args, now_unix=2000)
    assert claim.path.parent == f.old_claim.path.parent / CONTINUATION_DIRECTORY
    assert claim.bootstrap().authorized_continuation == token.metadata
    assert claim.bootstrap().remaining_role_limits == token.metadata["remaining_role_limits"]
    assert claim_correction(f.new, f.admission(f.new, token), **args, now_unix=2100) == claim
    assert all(p.read_bytes() == raw for p, raw in before.items()) and f.campaign.read_bytes() == campaign


@pytest.mark.parametrize("change", ["request", "budget", "source-attempts", "deadline", "runtime", "native", "bundle", "review"])
def test_request_and_actual_spent_capacity_are_not_declarations(tmp_path, correction, change):
    f = fixture(tmp_path, correction)
    if change in {"request", "budget", "source-attempts", "deadline"}:
        if change == "request":
            f.new = f.new.model_copy(update={"affected_keys": (*f.new.affected_keys, "unreviewed")})
        elif change == "deadline":
            f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"absolute_deadline_unix": 99999.0})})
        else:
            key = "codex_run_max_calls" if change == "budget" else "source_max_attempts"
            config = {**f.new.execution.configuration, key: f.old.execution.configuration[key] + 1}
            f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"configuration": config})})
        if change != "request":
            refresh_review(f)
    elif change == "runtime":
        runtime = json.loads((f.roots["original-child"] / "runtime-state.json").read_bytes())
        runtime["counters"][f.role] += 1
        f.authority = f.authority.model_copy(update={"terminal_runtime": f.save("original-child", "runtime-state.json", runtime)})
    elif change == "native":
        f.authority = f.authority.model_copy(update={"native_artifacts": f.authority.native_artifacts[1:]})
    elif change == "bundle":
        f.authority = f.authority.model_copy(update={"owner_input_bundle": f.save("policy", "other-bundle.json", {})})
    else:
        f.review_value = f.review_value.model_copy(update={"reviewer_id": "implementer"})
        f.authority = f.authority.model_copy(update={"review": f.save("policy", "continuation-review.json", f.review_value.model_dump(mode="json"))})
    with pytest.raises(CorrectionContractProblem):
        qualify(f)


def test_one_fixed_slot_even_when_another_child_is_reviewed(tmp_path, correction):
    f = fixture(tmp_path, correction)
    token = qualify(f)
    claim_correction(f.new, f.admission(f.new, token), campaign_path=f.campaign, execution_record={},
        authorized_continuation=token, now_unix=2000)
    continuation = f.old_claim.path.parent / CONTINUATION_DIRECTORY
    f.roots["new-slot"] = continuation
    # Retest admission only recognizes the original and fixed development-cycle
    # claim, even if a caller supplies the continuation's genuine exact bytes.
    attempted_retest = SimpleNamespace(original_claim=f.binding("new-slot", "claim.json"),
        original_request=f.binding("new-slot", "request.json"))
    with pytest.raises(CorrectionContractProblem, match="original_claim_path"):
        implementation_retest_roots(tmp_path / "retest.json", f.campaign, f.new, authority=attempted_retest)
    f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={
        "child_run_id": "research-codex-another", "output_path": str(tmp_path / "research-codex-another")})})
    refresh_review(f)
    token = qualify(f)
    with pytest.raises(CorrectionContractProblem, match="already_claimed"):
        claim_correction(f.new, f.admission(f.new, token), campaign_path=f.campaign, execution_record={},
            authorized_continuation=token, now_unix=2000)
    with pytest.raises(CorrectionContractProblem, match="invalid_predecessor"):
        authorized_continuation_roots(tmp_path / "authority.json", f.campaign, f.new, predecessor="authorized-continuation")


def test_source_allowance_deducts_http_attempts_not_action_count(tmp_path, correction):
    f = fixture(tmp_path, correction)
    action = f.save("original-child", "sources/action-state.json", {"attempts": 4})
    http = f.save("original-child", "sources/http-budget/state.json", {"attempts": 8})
    f.authority = f.authority.model_copy(update={"source_artifacts": (
        *(b for b in f.authority.source_artifacts if b.path != action.path), action, http)})
    config = {**f.new.execution.configuration,
        "source_max_actions": f.old.execution.configuration["source_max_actions"] - 4,
        "source_max_attempts": f.old.execution.configuration["source_max_attempts"] - 8}
    f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"configuration": config})})
    refresh_review(f)
    token = qualify(f)
    assert token.metadata["used_source_actions"] == 4 and token.metadata["used_source_attempts"] == 8
    config["source_max_attempts"] += 4
    refresh_review(f)
    with pytest.raises(CorrectionContractProblem, match="allocation_changed"):
        qualify(f)
