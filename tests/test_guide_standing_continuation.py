"""Standing permission keeps a finite pool and each previous terminal claim."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_guide_authorized_continuation import fixture as first_fixture
from test_guide_authorized_continuation import qualify as qualify_first
from test_guide_correction_contracts import correction as correction

from pipeline.research.guide_correction_cycle import (
    STANDING_CONTINUATION_DIRECTORY,
    AuthorizedContinuationAuthorityV2,
    AuthorizedContinuationAuthorityV3,
    AuthorizedContinuationReviewV2,
    continuation_history_accounting,
    parse_authorized_continuation_authority_json,
    qualify_authorized_continuation,
)
from pipeline.research.guide_correction_runtime import claim_correction
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, correction):
    f = first_fixture(tmp_path, correction)
    qualified = qualify_first(f)
    first = claim_correction(f.new, f.admission(f.new, qualified), campaign_path=f.campaign,
        execution_record={}, authorized_continuation=qualified, now_unix=2000)
    f.first_request, f.first_authority = f.new, f.authority
    f.roots["first-child"] = f.admission(f.new, qualified).canonical_output_path
    f.roots["first-claim"] = first.path.parent
    first_run = f.new.execution.child_run_id
    frozen = {"run_id": first_run, "configuration": f.new.execution.configuration,
        "guide_authorized_continuation": qualified.metadata,
        "guide_correction_lineage": first.bootstrap().lineage}
    operation = "first-source-read"
    native = {"run_id": first_run, "operation_id": operation, "role": f.role}
    for name, value in (("codex-request.json", native), ("codex-dispatch.json", {"request_fingerprint": digest(native)}),
            ("codex-response-receipt.json", {"request_fingerprint": digest(native), "returncode": 0, "redacted": False})):
        f.save("first-child", f"model-operations/{operation}/{name}", value)
    f.ledger["runs"][first_run] = {"status": "incomplete", "max_calls": f.new.execution.configuration["codex_run_max_calls"],
        "max_tokens": f.new.execution.configuration["codex_run_max_tokens"]}
    f.ledger["operations"][first_run + "/" + operation] = {"id": operation, "run": first_run, "role": f.role,
        "fingerprint": digest(native), "status": "completed", "input_tokens": 80, "output_tokens": 20, "reserved_tokens": 500}
    f.campaign.write_bytes(canonical_bytes(f.ledger))
    f.save("first-child", "runtime-state.json", {"state": "incomplete", "configuration_hash": digest(frozen),
        "deadline": f.new.execution.absolute_deadline_unix, "limits": qualified.metadata["remaining_role_limits"],
        "counters": {f.role: 1}, "counted_operations": {f.role: [operation]}})
    report = f.save("first-child", "guide-report.json", {"complete": False, "run_id": first_run,
        "frozen_digest": digest(frozen), "lineage": frozen["guide_correction_lineage"]})
    successor = f.save("first-child", "correction/successor.json", {"request_sha256": digest(f.new.model_dump(mode="json"))})
    f.save("first-child", "sources/action-state.json", {"attempts": 1})
    f.save("first-child", "sources/results/read.json", {"status": "completed", "request": {"reread": True},
        "fingerprint": digest({"reread": True}), "result": {"same": "original"}, "result_hash": digest({"same": "original"})})
    f.save("first-child", "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {report.path: report.raw_sha256, successor.path: successor.raw_sha256}})
    config = {**f.new.execution.configuration, "codex_run_max_calls": f.new.execution.configuration["codex_run_max_calls"] - 1,
        "codex_run_max_tokens": f.new.execution.configuration["codex_run_max_tokens"] - 100,
        "source_max_actions": f.new.execution.configuration["source_max_actions"] - 1}
    f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"child_run_id": "research-codex-standing-02",
        "output_path": str(tmp_path / "research-codex-standing-02"), "absolute_deadline_unix": 4000.0, "configuration": config})})
    f.prior_claims = (f.binding("first-claim", "claim.json"),)
    history = continuation_history_accounting(f.campaign, f.new, roots=f.roots, claims=f.prior_claims)
    authorization = f.save("policy", "standing-authorization.json", {"owner": "Any further necessary continuation within this scope and remaining pool."})
    review = AuthorizedContinuationReviewV2(**{key: value for key, value in f.review_value.model_dump(mode="json").items()
        if key != "schema_version"}, prior_history_sha256=digest(history), max_attempts=16)
    review = review.model_copy(update={"authorization_raw_sha256": authorization.raw_sha256,
        "new_request_sha256": digest(f.new.model_dump(mode="json"))})
    f.review_v2 = review
    f.authority = AuthorizedContinuationAuthorityV2(**{**f.first_authority.model_dump(mode="python"),
        "schema_version": "authorized_continuation_authority.v2", "authorization": authorization,
        "review": f.save("policy", "standing-review.json", review.model_dump(mode="json")),
        "new_request_sha256": digest(f.new.model_dump(mode="json")), "prior_continuation_claims": f.prior_claims,
        "prior_history_sha256": digest(history), "max_attempts": 16})
    return f


def qualify(f):
    return qualify_authorized_continuation(f.authority, request=f.new, campaign_path=f.campaign, roots=f.roots, now_unix=3000)


def test_standing_attempt_deducts_old_usage_and_keeps_separate_immutable_claim(tmp_path, correction):
    f = fixture(tmp_path, correction)
    prior_bytes = {p: p.read_bytes() for root in (f.roots["first-child"], f.roots["first-claim"])
        for p in root.rglob("*") if p.is_file()}
    token = qualify(f)
    assert token.metadata["remaining_role_limits"][f.role] == f.old.execution.configuration["research_turns"] - 2
    assert token.metadata["remaining_caps"]["codex_run_max_calls"] == f.first_request.execution.configuration["codex_run_max_calls"] - 1
    assert token.metadata["remaining_caps"]["source_max_actions"] == f.first_request.execution.configuration["source_max_actions"] - 1
    args = dict(campaign_path=f.campaign, execution_record={}, authorized_continuation=token, now_unix=3000)
    # The fixture admission timestamp precedes this new window, which remains
    # within the same finite configuration duration.
    claim = claim_correction(f.new, f.admission(f.new, token), **args)
    assert claim.path.parent == f.old_claim.path.parent / STANDING_CONTINUATION_DIRECTORY / digest(f.new.model_dump(mode="json"))
    assert claim_correction(f.new, f.admission(f.new, token), **args) == claim
    assert all(p.read_bytes() == value for p, value in prior_bytes.items())
    assert parse_authorized_continuation_authority_json(f.first_authority.model_dump_json()) == f.first_authority


@pytest.mark.parametrize("fault", ["omitted", "duplicate", "scope", "restore-calls", "active-prior", "history", "attempt-limit"])
def test_standing_permission_cannot_reset_history_scope_or_pool(tmp_path, correction, fault):
    f = fixture(tmp_path, correction)
    if fault == "omitted":
        f.authority = f.authority.model_copy(update={"prior_continuation_claims": ()})
    elif fault == "duplicate":
        f.authority = f.authority.model_copy(update={"prior_continuation_claims": (*f.prior_claims, *f.prior_claims)})
    elif fault in {"scope", "restore-calls"}:
        if fault == "scope":
            f.new = f.new.model_copy(update={"affected_keys": (*f.new.affected_keys, "another-story")})
        else:
            f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"configuration": {
                **f.new.execution.configuration, "codex_run_max_calls": f.first_request.execution.configuration["codex_run_max_calls"]}})})
        f.review_v2 = f.review_v2.model_copy(update={"new_request_sha256": digest(f.new.model_dump(mode="json"))})
        f.authority = f.authority.model_copy(update={"new_request_sha256": digest(f.new.model_dump(mode="json")),
            "review": f.save("policy", "standing-review.json", f.review_v2.model_dump(mode="json"))})
    elif fault == "active-prior":
        value = json.loads((f.roots["first-child"] / "runtime-state.json").read_bytes())
        value["state"] = "researching"
        f.save("first-child", "runtime-state.json", value)
    elif fault == "history":
        f.authority = f.authority.model_copy(update={"prior_history_sha256": "0" * 64})
    else:
        f.review_v2 = f.review_v2.model_copy(update={"max_attempts": 1})
        f.authority = f.authority.model_copy(update={"max_attempts": 1,
            "review": f.save("policy", "standing-review.json", f.review_v2.model_dump(mode="json"))})
    with pytest.raises(ValueError):
        qualify(f)


def test_two_prior_runs_with_identical_operation_names_are_both_charged(tmp_path, correction):
    f = fixture(tmp_path, correction)
    second_request = f.new
    token = qualify(f)
    second = claim_correction(second_request, f.admission(second_request, token), campaign_path=f.campaign,
        execution_record={}, authorized_continuation=token, now_unix=3000)
    f.roots["second-child"] = Path(second_request.execution.output_path)
    f.roots["second-claim"] = second.path.parent
    run_id, operation = second_request.execution.child_run_id, "first-source-read"
    frozen = {"run_id": run_id, "configuration": second_request.execution.configuration,
        "guide_authorized_continuation": token.metadata, "guide_correction_lineage": second.bootstrap().lineage}
    native = {"run_id": run_id, "operation_id": operation, "role": f.role}
    for name, value in (("codex-request.json", native), ("codex-dispatch.json", {"request_fingerprint": digest(native)}),
            ("codex-response-receipt.json", {"request_fingerprint": digest(native), "returncode": 0, "redacted": False})):
        f.save("second-child", f"model-operations/{operation}/{name}", value)
    f.ledger["runs"][run_id] = {"status": "incomplete", "max_calls": second_request.execution.configuration["codex_run_max_calls"],
        "max_tokens": second_request.execution.configuration["codex_run_max_tokens"]}
    f.ledger["operations"][run_id + "/" + operation] = {"id": operation, "run": run_id, "role": f.role,
        "fingerprint": digest(native), "status": "completed", "input_tokens": 80, "output_tokens": 20, "reserved_tokens": 500}
    f.campaign.write_bytes(canonical_bytes(f.ledger))
    f.save("second-child", "runtime-state.json", {"state": "incomplete", "configuration_hash": digest(frozen),
        "deadline": second_request.execution.absolute_deadline_unix, "limits": token.metadata["remaining_role_limits"],
        "counters": {f.role: 1}, "counted_operations": {f.role: [operation]}})
    report = f.save("second-child", "guide-report.json", {"run_id": run_id, "frozen_digest": digest(frozen), "lineage": frozen["guide_correction_lineage"]})
    successor = f.save("second-child", "correction/successor.json", {"request_sha256": digest(second_request.model_dump(mode="json"))})
    f.save("second-child", "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {report.path: report.raw_sha256, successor.path: successor.raw_sha256}})
    f.new = second_request.model_copy(update={"execution": second_request.execution.model_copy(update={
        "child_run_id": "research-codex-standing-03", "output_path": str(tmp_path / "research-codex-standing-03"),
        "absolute_deadline_unix": 5000.0, "configuration": {**second_request.execution.configuration,
            "codex_run_max_calls": second_request.execution.configuration["codex_run_max_calls"] - 1,
            "codex_run_max_tokens": second_request.execution.configuration["codex_run_max_tokens"] - 100}})})
    claims = (*f.prior_claims, f.binding("second-claim", "claim.json"))
    history = continuation_history_accounting(f.campaign, f.new, roots=f.roots, claims=claims)
    f.review_v2 = f.review_v2.model_copy(update={"new_request_sha256": digest(f.new.model_dump(mode="json")), "prior_history_sha256": digest(history)})
    f.authority = f.authority.model_copy(update={"prior_continuation_claims": claims, "prior_history_sha256": digest(history),
        "new_request_sha256": digest(f.new.model_dump(mode="json")),
        "review": f.save("policy", "standing-review-03.json", f.review_v2.model_dump(mode="json"))})
    next_token = qualify(f)
    assert len(next_token.metadata["prior_continuations"]) == 2
    assert sum(row["accounting"]["used_calls"] for row in history) == 2
    assert next_token.metadata["remaining_role_limits"][f.role] == f.old.execution.configuration["research_turns"] - 3
    f.authority = f.authority.model_copy(update={"prior_continuation_claims": f.prior_claims})
    with pytest.raises(ValueError, match="inventory_changed"):
        qualify(f)


def test_v3_checkpoint_declaration_never_substitutes_for_qualified_owner(tmp_path, correction):
    f = fixture(tmp_path, correction)
    old_hash = digest(f.authority.model_dump(mode="json"))
    assert digest(parse_authorized_continuation_authority_json(f.authority.model_dump_json()).model_dump(mode="json")) == old_hash
    checkpoint = f.save("policy", "declared-checkpoint.json", {"accepted": True})
    approval = f.save("policy", "handoff-approval.json", {"owner": "Approved the targeted checkpoint contract"})
    value = {**f.authority.model_dump(mode="json"), "schema_version": "authorized_continuation_authority.v3",
        "accepted_entry_checkpoint": checkpoint.model_dump(mode="json"), "handoff_authorization": approval.model_dump(mode="json")}
    authority = AuthorizedContinuationAuthorityV3.model_validate_json(canonical_bytes(value))
    assert parse_authorized_continuation_authority_json(authority.model_dump_json()) == authority
    for unqualified in (None, True, SimpleNamespace(validate=lambda: None)):
        with pytest.raises(ValueError, match="qualified_work_checkpoint_required"):
            qualify_authorized_continuation(authority, request=f.new, campaign_path=f.campaign,
                roots=f.roots, now_unix=3000, work_checkpoint=unqualified)
