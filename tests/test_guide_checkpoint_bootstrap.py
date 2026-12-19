"""A first v3 checkpoint continuation needs no invented v1 history.

Checkpoint/domain qualification and advance-scope checks use an explicit unit
seam after constructing the existing real checkpoint fixture. Claim files,
native receipt fixtures, terminal records and accounting validation remain real.
No test performs model inference or writes a project campaign ledger.
"""
from dataclasses import replace
from pathlib import Path

import pytest
from test_guide_authorized_continuation import fixture as first_fixture
from test_guide_correction_contracts import correction as correction
from test_guide_entry_checkpoint import fixture as entry_fixture

from pipeline.research.guide_correction_cycle import (
    CONTINUATION_DIRECTORY,
    STANDING_CONTINUATION_DIRECTORY,
    AuthorizedContinuationAuthorityV2,
    AuthorizedContinuationAuthorityV3,
    AuthorizedContinuationReviewV3,
    QualifiedAcceptedEntryCheckpoint,
    continuation_history_accounting,
    qualify_accepted_entry_checkpoint,
    qualify_authorized_continuation,
)
from pipeline.research.guide_correction_runtime import claim_correction
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, correction, monkeypatch):
    f = first_fixture(tmp_path / "policy", correction)
    entry = entry_fixture(tmp_path / "owner", correction)
    checked = qualify_accepted_entry_checkpoint(entry.loaded)
    f.roots.update(checked.artifact_roots)
    f.checkpoint = replace(checked, parent_request=f.old, parent_manifest=f.authority.terminal_manifest,
        artifact_roots=dict(f.roots))
    # The real owner/checkpoint and scope invariants have their own fixtures.
    # This file isolates spending-policy bootstrap and complete actual history.
    monkeypatch.setattr(QualifiedAcceptedEntryCheckpoint, "validate", lambda self: None)
    monkeypatch.setattr("pipeline.research.guide_correction_cycle.validate_checkpoint_advance_scope",
        lambda _prior, _request, _checkpoint: None)
    approval = f.save("policy", "checkpoint-handoff-approval.json", {"owner": "Advance qualified checkpoint"})
    f.review_v3 = AuthorizedContinuationReviewV3(**{key: value for key, value in f.review_value.model_dump(mode="json").items()
        if key != "schema_version"}, prior_history_sha256=digest([]), max_attempts=16,
        accepted_entry_checkpoint_raw_sha256=checked.state.raw_sha256,
        handoff_authorization_raw_sha256=approval.raw_sha256)
    f.authority = AuthorizedContinuationAuthorityV3.model_validate_json(canonical_bytes({
        **f.authority.model_dump(mode="json"), "schema_version": "authorized_continuation_authority.v3",
        "prior_continuation_claims": [], "prior_history_sha256": digest([]), "max_attempts": 16,
        "accepted_entry_checkpoint": checked.state.model_dump(mode="json"),
        "handoff_authorization": approval.model_dump(mode="json"),
        "review": f.save("policy", "checkpoint-review.json", f.review_v3.model_dump(mode="json")).model_dump(mode="json")}))
    return f


def qualify(f, checkpoint="current", now=2000):
    return qualify_authorized_continuation(f.authority, request=f.new, campaign_path=f.campaign,
        roots=f.roots, now_unix=now, work_checkpoint=f.checkpoint if checkpoint == "current" else checkpoint)


def test_first_checkpoint_bootstrap_has_empty_real_history_and_recovers_only_same_request(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, monkeypatch)
    before = f.campaign.read_bytes()
    token = qualify(f)
    assert token.metadata["schema_version"] == "qualified_authorized_continuation.v3"
    assert token.metadata["prior_continuations"] == []
    assert token.metadata["used_calls"] == 1 and token.metadata["used_tokens"] == 100
    assert token.metadata["remaining_role_limits"][f.role] == f.old.execution.configuration["research_turns"] - 1
    claim = claim_correction(f.new, f.admission(f.new, token), campaign_path=f.campaign,
        execution_record={}, authorized_continuation=token, now_unix=2000)
    assert claim.path.parent == f.old_claim.path.parent / STANDING_CONTINUATION_DIRECTORY / digest(f.new.model_dump(mode="json"))
    assert not (f.old_claim.path.parent / CONTINUATION_DIRECTORY / "claim.json").exists()
    assert claim.bootstrap().authorized_continuation == token.metadata
    assert claim_correction(f.new, f.admission(f.new, token), campaign_path=f.campaign,
        execution_record={}, authorized_continuation=qualify(f, now=2100), now_unix=2100) == claim
    assert f.campaign.read_bytes() == before


@pytest.mark.parametrize("fault", ["unqualified", "foreign_manifest", "foreign_request", "changed_state"])
def test_empty_history_does_not_replace_exact_qualified_predecessor(tmp_path, correction, monkeypatch, fault):
    f = fixture(tmp_path, correction, monkeypatch)
    checkpoint = f.checkpoint
    if fault == "unqualified":
        checkpoint = None
    elif fault == "foreign_manifest":
        checkpoint = replace(checkpoint, parent_manifest=f.save("policy", "foreign-manifest.json", {"foreign": True}))
    elif fault == "foreign_request":
        checkpoint = replace(checkpoint, parent_request=f.old.model_copy(update={"affected_keys": ("foreign",)}))
    else:
        f.authority = f.authority.model_copy(update={"accepted_entry_checkpoint": f.save("policy", "foreign-state.json", {})})
    with pytest.raises(ValueError, match="qualified_work_checkpoint_required|bootstrap_checkpoint_not_exact_predecessor|work_checkpoint_changed"):
        qualify(f, checkpoint)


def test_old_v2_empty_history_stays_invalid(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, monkeypatch)
    value = f.authority.model_dump(mode="json")
    value.update(schema_version="authorized_continuation_authority.v2")
    value.pop("accepted_entry_checkpoint")
    value.pop("handoff_authorization")
    with pytest.raises(ValueError, match="prior_continuation_claims"):
        AuthorizedContinuationAuthorityV2.model_validate_json(canonical_bytes(value))


def next_attempt(f, tmp_path):
    """Save one actual local v3 claim and its terminal charged receipt fixture."""
    token = qualify(f)
    prior_request = f.new
    claim = claim_correction(f.new, f.admission(f.new, token), campaign_path=f.campaign,
        execution_record={}, authorized_continuation=token, now_unix=2000)
    f.roots["bootstrap-child"] = Path(prior_request.execution.output_path)
    f.roots["bootstrap-claim"] = claim.path.parent
    run_id, operation = prior_request.execution.child_run_id, "first-source-read"
    frozen = {"run_id": run_id, "configuration": prior_request.execution.configuration,
        "guide_authorized_continuation": token.metadata, "guide_correction_lineage": claim.bootstrap().lineage}
    native = {"run_id": run_id, "operation_id": operation, "role": f.role}
    for path, value in (("codex-request.json", native), ("codex-dispatch.json", {"request_fingerprint": digest(native)}),
            ("codex-response-receipt.json", {"request_fingerprint": digest(native), "returncode": 0, "redacted": False})):
        f.save("bootstrap-child", f"model-operations/{operation}/{path}", value)
    f.ledger["runs"][run_id] = {"status": "incomplete", "max_calls": prior_request.execution.configuration["codex_run_max_calls"],
        "max_tokens": prior_request.execution.configuration["codex_run_max_tokens"]}
    f.ledger["operations"][run_id + "/" + operation] = {"id": operation, "run": run_id, "role": f.role,
        "fingerprint": digest(native), "status": "completed", "input_tokens": 80, "output_tokens": 20, "reserved_tokens": 500}
    f.campaign.write_bytes(canonical_bytes(f.ledger))
    f.save("bootstrap-child", "runtime-state.json", {"state": "incomplete", "configuration_hash": digest(frozen),
        "deadline": prior_request.execution.absolute_deadline_unix, "limits": token.metadata["remaining_role_limits"],
        "counters": {f.role: 1}, "counted_operations": {f.role: [operation]}})
    report = f.save("bootstrap-child", "guide-report.json", {"run_id": run_id, "frozen_digest": digest(frozen),
        "lineage": frozen["guide_correction_lineage"]})
    successor = f.save("bootstrap-child", "correction/successor.json", {"request_sha256": digest(prior_request.model_dump(mode="json"))})
    f.save("bootstrap-child", "sources/action-state.json", {"attempts": 2})
    f.save("bootstrap-child", "sources/http-budget/state.json", {"attempts": 3})
    manifest = f.save("bootstrap-child", "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {report.path: report.raw_sha256, successor.path: successor.raw_sha256}})
    config = {**prior_request.execution.configuration,
        "codex_run_max_calls": prior_request.execution.configuration["codex_run_max_calls"] - 1,
        "codex_run_max_tokens": prior_request.execution.configuration["codex_run_max_tokens"] - 100,
        "source_max_actions": prior_request.execution.configuration["source_max_actions"] - 2,
        "source_max_attempts": prior_request.execution.configuration["source_max_attempts"] - 3}
    context = f.new.decision_context.model_copy(update={"parent_manifest": manifest})
    f.new = f.new.model_copy(update={"parent_run_id": run_id, "parent_manifest": manifest, "decision_context": context,
        "execution": f.new.execution.model_copy(update={"child_run_id": "research-codex-bootstrap-02",
            "output_path": str(tmp_path / "research-codex-bootstrap-02"), "absolute_deadline_unix": 4000.0,
            "configuration": config})})
    f.checkpoint = replace(f.checkpoint, parent_request=prior_request, parent_manifest=manifest)
    claims = (f.binding("bootstrap-claim", "claim.json"),)
    history = continuation_history_accounting(f.campaign, f.new, roots=f.roots, claims=claims, work_checkpoint=f.checkpoint)
    bundle = f.save("policy", "bundle-02.json", {"parent_manifest": manifest.model_dump(mode="json")})
    f.review_v3 = f.review_v3.model_copy(update={"prior_history_sha256": digest(history),
        "new_request_sha256": digest(f.new.model_dump(mode="json")), "owner_input_bundle_raw_sha256": bundle.raw_sha256})
    f.authority = f.authority.model_copy(update={"prior_continuation_claims": claims, "prior_history_sha256": digest(history),
        "new_request_sha256": digest(f.new.model_dump(mode="json")), "owner_input_bundle": bundle,
        "review": f.save("policy", "checkpoint-review-02.json", f.review_v3.model_dump(mode="json"))})
    return token, history


def test_second_checkpoint_without_v1_subtracts_every_spend_and_cannot_omit_actual_claim(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, monkeypatch)
    first, history = next_attempt(f, tmp_path)
    token = qualify(f, now=3000)
    assert len(history) == len(token.metadata["prior_continuations"]) == 1
    assert not (f.old_claim.path.parent / CONTINUATION_DIRECTORY / "claim.json").exists()
    remaining = token.metadata["remaining_caps"]
    for field, spent in (("codex_run_max_calls", 1), ("codex_run_max_tokens", 100),
                         ("source_max_actions", 2), ("source_max_attempts", 3)):
        assert remaining[field] == first.metadata["remaining_caps"][field] - spent
    assert token.metadata["remaining_role_limits"][f.role] == first.metadata["remaining_role_limits"][f.role] - 1
    omitted_review = f.review_v3.model_copy(update={"prior_history_sha256": digest([])})
    f.authority = f.authority.model_copy(update={"prior_continuation_claims": (), "prior_history_sha256": digest([]),
        "review": f.save("policy", "omitted-history-review.json", omitted_review.model_dump(mode="json"))})
    with pytest.raises(ValueError, match="prior_claim_inventory_changed"):
        qualify(f, now=3000)
