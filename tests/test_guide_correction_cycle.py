"""A new authorized window preserves stopped attempts and admits only one child."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_implementation_retest import fixture as retest_fixture

from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    GuideCorrectionRequestV2,
    GuideDecisionContext,
    GuideQuestionAssessmentSet,
    GuideQuestionVersion,
    validate_correction_request,
)
from pipeline.research.guide_correction_cycle import (
    CYCLE_DIRECTORY,
    DevelopmentCycleAuthority,
    DevelopmentCycleReview,
    development_cycle_accounting,
    qualify_development_cycle,
)
from pipeline.research.guide_correction_runtime import claim_correction
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, correction):
    f = retest_fixture(tmp_path, correction)
    old = f.old
    versions = tuple(GuideQuestionVersion(key=key, assessment_role="entry_source_questions", question_sha256=value)
        for key, value in old.question_revisions.items())
    context = GuideDecisionContext(owner=old.owner, page_id=old.page_id, depiction_key=old.depiction_key,
        parent_manifest=old.parent_manifest, sources=old.sources, owner_records_sha256=digest("complete owner records"),
        assessment_sets=(GuideQuestionAssessmentSet(role="entry_source_questions", artifacts=(old.inputs[0].artifacts[0],),
            collection_sha256=digest("questions"), questions=versions),), owner_question_versions=versions)
    payload = old.model_dump(mode="json")
    payload.update(schema_version="guide_correction_request.v2", decision_context=context.model_dump(mode="json"))
    payload["execution"].update(child_run_id="research-codex-new-cycle", output_path=str(tmp_path / "research-codex-new-cycle"),
        absolute_deadline_unix=2500.0)
    payload["execution"]["profile"]["code_sha256"] = digest("reviewed cycle implementation")
    f.new = GuideCorrectionRequestV2.model_validate_json(canonical_bytes(payload))
    manifest_path = f.roots["original-child"] / "run-manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["artifacts"]["guide-report.json"] = f.report.raw_sha256
    manifest_path.write_bytes(canonical_bytes(manifest))
    policy = f.save("policy", "cycle-policy.json", {"cycle": "handoff-repair-20261124", "one_attempt_per_root_page": True})
    authorization = f.save("policy", "authorization.json", {"owner": "Authorized the November 24 repair and new cycle."})
    review = DevelopmentCycleReview(implementer_id="implementer", reviewer_id="independent-reviewer", disposition="accepted",
        policy_raw_sha256=policy.raw_sha256, authorization_raw_sha256=authorization.raw_sha256,
        previous_code_sha256=old.execution.profile.code_sha256, reviewed_code_sha256=f.new.execution.profile.code_sha256,
        new_request_sha256=digest(f.new.model_dump(mode="json")), reason="Scoped state handoff repair; no publication approval.")
    f.authority = DevelopmentCycleAuthority(predecessor="original", policy=policy, authorization=authorization,
        review=f.save("policy", "cycle-review.json", review.model_dump(mode="json")),
        original_claim=f.binding("original-claim", "claim.json"), original_request=f.binding("original-claim", "request.json"),
        predecessor_claim=f.binding("original-claim", "claim.json"), predecessor_request=f.binding("original-claim", "request.json"),
        terminal_manifest=f.binding("original-child", "run-manifest.json"), terminal_runtime=f.runtime,
        terminal_report=f.report, terminal_successor=f.successor,
        accounting_sha256=digest(development_cycle_accounting(f.campaign, old.execution.child_run_id, old.execution.child_run_id)),
        new_request_sha256=digest(f.new.model_dump(mode="json")))
    original, snapshot, roots = correction
    f.admission = lambda request: validate_correction_request(request, roots=roots,
        snapshot=replace(snapshot, decision_context=request.decision_context, question_revisions=request.question_revisions), now_unix=2000)
    return f


def qualify(f, *, now=2000):
    return qualify_development_cycle(f.authority, request=f.new, campaign_path=f.campaign, roots=f.roots, now_unix=now)


def refresh_review(f):
    """Keep independent review bound when a negative tests another invariant."""
    review = json.loads((f.roots["policy"] / "cycle-review.json").read_bytes())
    review.update(new_request_sha256=digest(f.new.model_dump(mode="json")), reviewed_code_sha256=f.new.execution.profile.code_sha256)
    f.authority = f.authority.model_copy(update={"new_request_sha256": digest(f.new.model_dump(mode="json")),
        "review": f.save("policy", "cycle-review.json", review)})


def test_new_cycle_uses_fresh_window_and_identical_restart_only(tmp_path, correction):
    f = fixture(tmp_path, correction)
    retained = {path: path.read_bytes() for root in (f.roots["original-child"], f.old_claim.path.parent)
        for path in root.rglob("*") if path.is_file()}
    ledger = f.campaign.read_bytes()
    qualified = qualify(f)
    args = dict(campaign_path=f.campaign, execution_record={"native": "cycle"}, development_cycle=qualified, now_unix=2000)
    claim = claim_correction(f.new, f.admission(f.new), **args)
    assert claim.path.parent == f.old_claim.path.parent / CYCLE_DIRECTORY
    assert claim.bootstrap().absolute_deadline_unix == 2500.0 > f.old.execution.absolute_deadline_unix
    assert claim.bootstrap().development_cycle == qualified.metadata
    assert claim.bootstrap().lineage["development_cycle_id"] == "handoff-repair-20261124"
    assert claim_correction(f.new, f.admission(f.new), **{**args, "now_unix": 2100}) == claim
    assert all(path.read_bytes() == raw for path, raw in retained.items())
    assert f.campaign.read_bytes() == ledger and not f.admission(f.new).canonical_output_path.exists()


def test_zero_operation_terminal_predecessor_is_supported(tmp_path, correction):
    f = fixture(tmp_path, correction)
    f.ledger["operations"] = {}
    f.campaign.write_bytes(canonical_bytes(f.ledger))
    runtime = json.loads((f.roots["original-child"] / "runtime-state.json").read_bytes())
    runtime.update(counters={}, counted_operations={})
    f.authority = f.authority.model_copy(update={"terminal_runtime": f.save("original-child", "runtime-state.json", runtime),
        "accounting_sha256": digest(development_cycle_accounting(f.campaign, f.old.execution.child_run_id, f.old.execution.child_run_id))})
    assert qualify(f).metadata["predecessor_child_run_id"] == f.old.execution.child_run_id


def test_used_retest_slot_is_preserved_as_terminal_predecessor(tmp_path, correction):
    f = fixture(tmp_path, correction)
    old_directory = f.old_claim.path.parent
    predecessor = f.old.model_copy(update={"execution": f.old.execution.model_copy(update={
        "child_run_id": "research-codex-used-retest", "output_path": str(tmp_path / "used-retest"),
        "profile": f.old.execution.profile.model_copy(update={"code_sha256": digest("old retest implementation")})})})
    prior_root = tmp_path / "used-retest"
    f.roots["used-retest"] = prior_root
    f.roots["used-retest-admission"] = old_directory / "implementation-retest"
    prior_claim = {"schema_version": "guide_correction_claim.v1", "created_at_unix": 1100,
        "binding": {"request_sha256": digest(predecessor.model_dump(mode="json")),
            "child_run_id": predecessor.execution.child_run_id, "campaign_path": str(f.campaign.resolve()),
            "output_path": str(prior_root.resolve())}, "implementation_retest": {"recorded": True}}
    claim_binding = f.save("used-retest-admission", "claim.json", prior_claim)
    request_binding = f.save("used-retest-admission", "request.json", predecessor.model_dump(mode="json"))
    frozen = {"run_id": predecessor.execution.child_run_id, "configuration": predecessor.execution.configuration,
        "guide_correction_lineage": {"claim_sha256": digest(prior_claim)}}
    runtime = f.save("used-retest", "runtime-state.json", {"state": "incomplete", "configuration_hash": digest(frozen),
        "deadline": predecessor.execution.absolute_deadline_unix})
    successor = f.save("used-retest", "correction/successor.json", {"request_sha256": digest(predecessor.model_dump(mode="json")),
        "owner_decision": "blocked", "selected_result": "parent"})
    report = f.save("used-retest", "guide-report.json", {"run_id": predecessor.execution.child_run_id,
        "complete": False, "status": "incomplete", "frozen_digest": digest(frozen),
        "lineage": frozen["guide_correction_lineage"], "pages": {f.old.page_id: {"status": "incomplete"}}})
    manifest = f.save("used-retest", "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {report.path: report.raw_sha256, successor.path: successor.raw_sha256}})
    f.ledger["runs"][predecessor.execution.child_run_id] = {"status": "incomplete",
        "max_calls": predecessor.execution.configuration["codex_run_max_calls"],
        "max_tokens": predecessor.execution.configuration["codex_run_max_tokens"]}
    f.campaign.write_bytes(canonical_bytes(f.ledger))
    f.authority = f.authority.model_copy(update={"predecessor": "implementation_retest", "predecessor_claim": claim_binding,
        "predecessor_request": request_binding, "terminal_manifest": manifest, "terminal_runtime": runtime,
        "terminal_report": report, "terminal_successor": successor,
        "accounting_sha256": digest(development_cycle_accounting(f.campaign, f.old.execution.child_run_id, predecessor.execution.child_run_id))})
    old_bytes = (old_directory / "implementation-retest/claim.json").read_bytes()
    token = qualify(f)
    claim = claim_correction(f.new, f.admission(f.new), campaign_path=f.campaign, execution_record={},
        development_cycle=token, now_unix=2000)
    assert claim.path.parent.name == CYCLE_DIRECTORY
    assert (old_directory / "implementation-retest/claim.json").read_bytes() == old_bytes
    assert token.metadata["predecessor_child_run_id"] == predecessor.execution.child_run_id


def test_retained_source_checkpoint_is_bound_to_manifested_predecessor_receipt(tmp_path, correction):
    f = fixture(tmp_path, correction)
    checkpoint = f.save("original-child", "correction/retained-entry-source-reuse.json", {"authenticated": "old phase proof"})
    manifest = json.loads((f.roots["original-child"] / "run-manifest.json").read_bytes())
    manifest["artifacts"][checkpoint.path] = checkpoint.raw_sha256
    f.authority = f.authority.model_copy(update={"terminal_manifest": f.save("original-child", "run-manifest.json", manifest),
        "retained_source_checkpoint": checkpoint})
    assert qualify(f).metadata["retained_source_checkpoint"] == checkpoint.model_dump(mode="json")
    f.authority = f.authority.model_copy(update={"retained_source_checkpoint": f.save("policy", "wrong-checkpoint.json", {})})
    with pytest.raises(CorrectionContractProblem, match="source_checkpoint_not_manifested"):
        qualify(f)


@pytest.mark.parametrize("change", ["scope", "sources", "question_keys", "budget", "timeout", "model", "unreviewed", "window"])
def test_cycle_cannot_broaden_or_relabel_original_authority(tmp_path, correction, change):
    f = fixture(tmp_path, correction)
    if change == "scope":
        f.new = f.new.model_copy(update={"affected_keys": (*f.new.affected_keys, "unrelated")})
    elif change == "sources":
        f.new = f.new.model_copy(update={"sources": f.new.sources.model_copy(update={"capture_view_sha256": digest("foreign")})})
    elif change == "question_keys":
        f.new = f.new.model_copy(update={"question_revisions": {**f.new.question_revisions, "extra": digest("new")}})
    elif change == "budget":
        config = {**f.new.execution.configuration, "codex_run_max_calls": f.old.execution.configuration["codex_run_max_calls"] + 1}
        f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"configuration": config})})
    elif change == "window":
        f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"absolute_deadline_unix": 50000.0})})
    else:
        key = "model" if change == "model" else "request_timeout_seconds" if change == "timeout" else "code_sha256"
        value = "another-model" if change == "model" else 3600 if change == "timeout" else digest("unreviewed")
        f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={
            "profile": f.new.execution.profile.model_copy(update={key: value})})})
    if change == "unreviewed":
        f.authority = f.authority.model_copy(update={"new_request_sha256": digest(f.new.model_dump(mode="json"))})
    else:
        refresh_review(f)
    with pytest.raises(CorrectionContractProblem):
        qualify(f)


def test_second_child_and_deadline_cannot_reset_fixed_cycle_slot(tmp_path, correction):
    f = fixture(tmp_path, correction)
    first = claim_correction(f.new, f.admission(f.new), campaign_path=f.campaign, execution_record={},
        development_cycle=qualify(f), now_unix=2000)
    before = first.path.read_bytes()
    f.new = f.new.model_copy(update={"execution": f.new.execution.model_copy(update={"child_run_id": "research-codex-second",
        "output_path": str(tmp_path / "research-codex-second"), "absolute_deadline_unix": 2600.0})})
    refresh_review(f)
    with pytest.raises(CorrectionContractProblem, match="already_claimed"):
        claim_correction(f.new, f.admission(f.new), campaign_path=f.campaign, execution_record={},
            development_cycle=qualify(f), now_unix=2000)
    assert first.path.read_bytes() == before


@pytest.mark.parametrize("change", ["active_predecessor", "uncertain", "accounting", "accepted", "foreign_terminal", "expired"])
def test_terminal_history_accounting_and_deadline_must_be_exact(tmp_path, correction, change):
    f = fixture(tmp_path, correction)
    if change == "active_predecessor":
        f.ledger["runs"][f.old.execution.child_run_id]["status"] = "active"
        f.campaign.write_bytes(canonical_bytes(f.ledger))
        f.authority = f.authority.model_copy(update={"accounting_sha256": digest(development_cycle_accounting(
            f.campaign, f.old.execution.child_run_id, f.old.execution.child_run_id))})
    elif change == "uncertain":
        next(iter(f.ledger["operations"].values()))["status"] = "outcome_unknown"
        f.campaign.write_bytes(canonical_bytes(f.ledger))
    elif change == "accounting":
        next(iter(f.ledger["operations"].values()))["input_tokens"] += 1
        f.campaign.write_bytes(canonical_bytes(f.ledger))
    elif change == "accepted":
        successor = json.loads((f.roots["original-child"] / f.successor.path).read_bytes())
        successor["owner_decision"] = "accepted"
        f.authority = f.authority.model_copy(update={"terminal_successor": f.save("original-child", f.successor.path, successor)})
        manifest = json.loads((f.roots["original-child"] / "run-manifest.json").read_bytes())
        manifest["artifacts"][f.successor.path] = f.authority.terminal_successor.raw_sha256
        f.authority = f.authority.model_copy(update={"terminal_manifest": f.save("original-child", "run-manifest.json", manifest)})
    elif change == "foreign_terminal":
        f.authority = f.authority.model_copy(update={"terminal_runtime": f.save("policy", "foreign-runtime.json", {"state": "incomplete"})})
    with pytest.raises(CorrectionContractProblem):
        qualify(f, now=2501 if change == "expired" else 2000)


def test_rebased_question_revision_allowed_but_protected_text_is_not(tmp_path, correction):
    f = fixture(tmp_path, correction)
    f.new = f.new.model_copy(update={"question_revisions": {"start-question": digest("entry-owner revision")}})
    refresh_review(f)
    assert qualify(f)
    protected = f.new.preserved_records[0].model_copy(update={"canonical_sha256": digest("changed prose")})
    f.new = f.new.model_copy(update={"preserved_records": (protected,)})
    refresh_review(f)
    with pytest.raises(CorrectionContractProblem, match="substantive_scope_changed"):
        qualify(f)
